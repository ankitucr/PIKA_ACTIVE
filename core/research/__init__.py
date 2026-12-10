"""Native-first ingestion of public technical research as untrusted observations."""
from .claim_extractor import NativeResearchClaimExtractor
from .document_fetcher import DocumentFetchError, DocumentFetcher, FetchedDocument
from .paper_ingestor import TechnicalPaperIngestor
from .rfc_ingestor import RFCIngestor

class PublicResearchIngestor:
    """Fetch, parse, provenance-bind, and persist research without admitting trust."""

    def __init__(self, project_root, *, fetcher=None):
        from pathlib import Path
        self.root = Path(project_root).expanduser().resolve()
        self.fetcher = fetcher or DocumentFetcher()
        self.rfc = RFCIngestor()
        self.paper = TechnicalPaperIngestor()
        self.claims = NativeResearchClaimExtractor()

    def ingest(self, source: str, source_type: str = "auto") -> dict:
        import hashlib
        import json
        import os
        import re
        from datetime import datetime, timezone
        from pathlib import Path
        from .citation_provenance import build_citation_provenance

        if source_type not in {"auto", "rfc", "paper", "technical"}:
            raise ValueError("source_type must be auto, rfc, paper, or technical")
        document = self.fetcher.fetch(source)
        content = document.text
        inferred = source_type
        if inferred == "auto":
            inferred = "rfc" if re.search(r"(?im)^\s*(?:Request for Comments:|RFC\s+\d+)", content[:12000]) else "paper"
        parsed = self.rfc.parse(content) if inferred == "rfc" else self.paper.parse(content, content_type=document.content_type)
        provenance = build_citation_provenance(
            canonical_source=document.canonical_source,
            retrieval_timestamp=document.retrieved_at,
            revision=document.revision,
            document_date=parsed.get("metadata", {}).get("date"),
            document_sha256=document.sha256,
            references=parsed.get("references", []),
        )
        claims = self.claims.extract(parsed, provenance)
        record = {
            "schema": "pika.public_research_ingestion.v1",
            "source_type": inferred,
            "document": {
                "canonical_source": document.canonical_source,
                "content_type": document.content_type,
                "sha256": document.sha256,
                "bytes": document.byte_count,
                "retrieved_at": document.retrieved_at,
            },
            "parsed": parsed,
            "provenance": provenance,
            "claims": claims,
            "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
            "admission": "NOT_SUBMITTED_TO_TRUSTED_LEARNING",
        }
        knowledge = self.root / "PIKA_KNOWLEDGE"
        if knowledge.is_symlink():
            raise ValueError("PIKA_KNOWLEDGE symlink rejected")
        knowledge_existed = knowledge.exists()
        knowledge.mkdir(parents=True, exist_ok=True)
        from core.phase36.learning_admission import _secure_directory
        if not _secure_directory(knowledge, existed_before=knowledge_existed):
            raise ValueError("PIKA_KNOWLEDGE must have the existing owner-only security boundary")
        research_dir = knowledge / "research"
        if research_dir.is_symlink():
            raise ValueError("research storage symlink rejected")
        research_existed = research_dir.exists()
        research_dir.mkdir(parents=True, exist_ok=True)
        if not _secure_directory(research_dir, existed_before=research_existed):
            raise ValueError("research storage must have an owner-only ACL")
        target = research_dir / (document.sha256 + ".json")
        if target.exists() and target.is_symlink():
            raise ValueError("research record symlink rejected")
        encoded = (json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        temp = target.with_name(target.name + "." + hashlib.sha256(encoded).hexdigest()[:12] + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(temp, flags, 0o600)
            try:
                offset = 0
                while offset < len(encoded):
                    written = os.write(fd, encoded[offset:])
                    if written <= 0:
                        raise OSError("short research record write")
                    offset += written
                os.fsync(fd)
            finally:
                os.close(fd)
            if not target.exists():
                os.replace(temp, target)
            else:
                temp.unlink()
        finally:
            if temp.exists():
                temp.unlink()
        index = research_dir / "claims.jsonl"
        if index.is_symlink():
            raise ValueError("research claims index symlink rejected")
        rows = [json.dumps({"document_sha256": document.sha256, "claim": item}, sort_keys=True, ensure_ascii=False) + "\n" for item in claims]
        if rows:
            fd = os.open(index, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                for row in rows:
                    data = row.encode("utf-8")
                    offset = 0
                    while offset < len(data):
                        written = os.write(fd, data[offset:])
                        if written <= 0:
                            raise OSError("short research claim append")
                        offset += written
                os.fsync(fd)
            finally:
                os.close(fd)
        return {
            "success": True,
            "status": "INGESTED_UNVERIFIED_OBSERVATIONS",
            "document_sha256": document.sha256,
            "stored_record": str(target),
            "claim_count": len(claims),
            "claims": claims,
            "provenance": provenance,
            "trust": "UNVERIFIED_RESEARCH_OBSERVATION",
        }

__all__ = [
    "DocumentFetchError", "DocumentFetcher", "FetchedDocument",
    "RFCIngestor", "TechnicalPaperIngestor", "NativeResearchClaimExtractor",
    "PublicResearchIngestor",
]
