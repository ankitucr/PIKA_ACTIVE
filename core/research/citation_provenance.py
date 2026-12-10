"""Canonical, hash-bound document citation provenance."""
from __future__ import annotations

import hashlib
import re
from typing import Any


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_citation_provenance(
    *,
    canonical_source: str,
    retrieval_timestamp: str,
    revision: str | None,
    document_date: str | None,
    document_sha256: str,
    references: list[dict[str, Any]] | list[str],
) -> dict[str, Any]:
    if not isinstance(document_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", document_sha256):
        raise ValueError("document_sha256 must be a lowercase SHA-256 digest")
    if not isinstance(canonical_source, str) or not canonical_source:
        raise ValueError("canonical_source is required")
    edges = []
    for item in references[:500]:
        target = item.get("target") if isinstance(item, dict) else item
        label = item.get("label", "") if isinstance(item, dict) else ""
        if not isinstance(target, str) or not target.strip():
            continue
        target = target.strip()[:1024]
        edges.append({
            "edge_id": _sha(document_sha256 + "\0" + target)[:24],
            "source_sha256": document_sha256,
            "target": target,
            "label": str(label)[:240],
            "relation": "cites",
        })
    return {
        "schema": "pika.citation_provenance.v1",
        "canonical_source": canonical_source[:4096],
        "retrieved_at": retrieval_timestamp,
        "revision": revision[:256] if isinstance(revision, str) else None,
        "document_date": document_date[:128] if isinstance(document_date, str) else None,
        "document_sha256": document_sha256,
        "citation_graph_edges": edges,
        "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
    }
