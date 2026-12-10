"""Deterministic native extraction of provenance-bound research observations."""
from __future__ import annotations

import hashlib
import re
from typing import Any


class NativeResearchClaimExtractor:
    """Extract bounded testable statements; never infer truth from publication."""

    _PATTERN = re.compile(
        r"\b(?:MUST NOT|SHOULD NOT|MUST|SHOULD|MAY|shall|requires?|ensures?|guarantees?|"
        r"supports?|prevents?|reduces?|increases?|we propose|we show|we demonstrate|"
        r"results? (?:show|indicate|demonstrate))\b",
        re.I,
    )

    def extract(self, parsed: dict[str, Any], provenance: dict[str, Any], *, limit: int = 200) -> list[dict[str, Any]]:
        if not isinstance(parsed, dict) or not isinstance(provenance, dict):
            raise TypeError("parsed document and provenance must be objects")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        document_sha = provenance.get("document_sha256")
        if not isinstance(document_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", document_sha):
            raise ValueError("valid document SHA-256 provenance is required")
        candidates: list[tuple[str, str, str]] = []
        for requirement in parsed.get("normative_requirements", []) if isinstance(parsed.get("normative_requirements"), list) else []:
            if isinstance(requirement, dict) and isinstance(requirement.get("text"), str):
                candidates.append((str(requirement.get("section", "")), requirement["keyword"], requirement["text"]))
        for item in parsed.get("claims", []) if isinstance(parsed.get("claims"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and self._PATTERN.search(item["text"]):
                candidates.append((str(item.get("section", "")), "CLAIM", item["text"]))
        if not candidates:
            for section in parsed.get("sections", []) if isinstance(parsed.get("sections"), list) else []:
                if not isinstance(section, dict):
                    continue
                paragraphs = section.get("paragraphs", [])
                if not isinstance(paragraphs, list):
                    paragraphs = [section.get("text", "")]
                for paragraph in paragraphs:
                    if isinstance(paragraph, str) and self._PATTERN.search(paragraph):
                        candidates.append((str(section.get("title", "")), "CLAIM", paragraph))
        results = []
        seen = set()
        for index, (section, kind, statement) in enumerate(candidates):
            statement = re.sub(r"\s+", " ", statement).strip()[:3000]
            if len(statement) < 30 or statement in seen:
                continue
            seen.add(statement)
            claim_id = hashlib.sha256(
                (document_sha + "\0" + section + "\0" + kind + "\0" + statement).encode("utf-8")
            ).hexdigest()[:32]
            results.append({
                "claim_id": claim_id,
                "statement": statement,
                "section": section[:180],
                "claim_kind": kind,
                "source_sha256": document_sha,
                "source": provenance.get("canonical_source"),
                "citation_provenance": provenance,
                "testable": kind != "CLAIM" or bool(re.search(r"\b(?:test|verify|measure|compare|assert|input|output|shall|must|should)\b", statement, re.I)),
                "status": "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE",
                "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
                "source_executed": False,
            })
            if len(results) >= limit:
                break
        return results
