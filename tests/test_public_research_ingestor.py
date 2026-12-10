from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.research import DocumentFetchError, DocumentFetcher, PublicResearchIngestor
from core.research.paper_ingestor import TechnicalPaperIngestor
from core.research.rfc_ingestor import RFCIngestor


RFC_FIXTURE = """Network Working Group
Request for Comments: 2119
Category: Best Current Practice
Title: Key words for use in RFCs to Indicate Requirement Levels
Date: March 1997

1. Introduction

The key words MUST, MUST NOT, REQUIRED, SHOULD, SHOULD NOT, RECOMMENDED,
MAY, and OPTIONAL are to be interpreted as described in this document.
Implementations MUST preserve the required behaviour. See RFC 8174.

2. Requirements

A client SHOULD validate the request before use.
A server MAY reject malformed input.

References
[1] RFC 8174
"""


def test_rfc_metadata_normative_sections_and_cross_references():
    parsed = RFCIngestor().parse(RFC_FIXTURE)
    assert parsed["metadata"]["rfc_number"] == 2119
    assert parsed["metadata"]["title"].startswith("Key words")
    assert parsed["sections"]
    keywords = {item["keyword"] for item in parsed["normative_requirements"]}
    assert {"MUST", "SHOULD", "MAY"} <= keywords
    assert any(item["target"] == "RFC 8174" for item in parsed["references"])


def test_paper_parser_extracts_abstract_sections_and_references():
    source = """# A Reproducible Systems Study

## Abstract
We show that deterministic fixtures make parser results repeatable across environments.

## Method
The parser uses fixed byte limits and explicit UTF-8 decoding.

## References
- Doe et al., Reproducible Parsing, 2024
"""
    parsed = TechnicalPaperIngestor().parse(source, content_type="text/markdown")
    assert parsed["metadata"]["title"] == "A Reproducible Systems Study"
    assert "deterministic fixtures" in parsed["abstract"]
    assert any(item["title"] == "Method" for item in parsed["sections"])
    assert parsed["references"]


def test_html_is_parsed_without_heavy_dependencies():
    parsed = TechnicalPaperIngestor().parse(
        "<html><body><h1>Secure Notes</h1><p>We propose a bounded parser for safe technical text.</p></body></html>",
        content_type="text/html",
    )
    assert parsed["metadata"]["title"] == "Secure Notes"
    assert parsed["claims"]


class FakeTransport:
    def __init__(self, body: bytes, content_type: str = "text/plain"):
        self.body = body
        self.content_type = content_type
        self.calls = 0

    def fetch(self, url: str, *, timeout: float, max_bytes: int):
        self.calls += 1
        assert timeout <= 60
        assert max_bytes > 0
        return {"body": self.body, "content_type": self.content_type, "url": url, "revision": "fixture-v1"}


def test_public_ingestor_persists_hash_bound_unverified_claims(tmp_path: Path):
    source = tmp_path / "sample-rfc.txt"
    source.write_text(RFC_FIXTURE, encoding="utf-8")
    result = PublicResearchIngestor(tmp_path).ingest(str(source), source_type="rfc")
    assert result["success"] is True
    assert result["trust"] == "UNVERIFIED_RESEARCH_OBSERVATION"
    assert result["claim_count"] >= 1
    assert all(item["status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE" for item in result["claims"])
    assert result["provenance"]["document_sha256"] == result["document_sha256"]
    stored = Path(result["stored_record"])
    record = json.loads(stored.read_text(encoding="utf-8"))
    assert record["admission"] == "NOT_SUBMITTED_TO_TRUSTED_LEARNING"
    assert (tmp_path / "PIKA_KNOWLEDGE" / "research" / "claims.jsonl").is_file()


def test_http_transport_is_injected_and_no_live_network_is_used():
    transport = FakeTransport(b"# Notes\nWe demonstrate deterministic behavior in a local fixture.", "text/markdown")
    doc = DocumentFetcher(http_transport=transport).fetch("https://example.org/paper.md")
    assert transport.calls == 1
    assert doc.sha256
    assert doc.text.startswith("# Notes")


def test_oversized_and_disallowed_content_type_are_rejected():
    with pytest.raises(DocumentFetchError):
        DocumentFetcher(max_bytes=4)._finish("file:///x", b"12345", "text/plain")
    transport = FakeTransport(b"%PDF", "application/pdf")
    with pytest.raises(DocumentFetchError):
        DocumentFetcher(http_transport=transport).fetch("https://example.org/paper.pdf")


def test_empty_or_malformed_local_input_is_rejected(tmp_path: Path):
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(DocumentFetchError):
        DocumentFetcher().fetch(str(empty))
    with pytest.raises(ValueError):
        RFCIngestor().parse("")
