"""Lightweight structured technical-paper and documentation parser."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "nav", "footer"}:
            self.hidden = True
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav", "footer"}:
            self.hidden = False
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def _extract_text(document: str, content_type: str) -> str:
    if content_type in {"text/html", "application/xhtml+xml"} or "<html" in document[:1000].lower():
        parser = _HTMLText()
        parser.feed(document)
        document = "\n".join(parser.parts)
    document = document.replace("\r\n", "\n").replace("\r", "\n")
    document = re.sub(r"^\s*[-*_]{3,}\s*$", "", document, flags=re.M)
    document = re.sub(r"[ \t]+", " ", document)
    return document.strip()


class TechnicalPaperIngestor:
    """Extract title, abstract, headings, claims, and references without PDF binaries."""

    SECTION_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?(abstract|introduction|background|related work|method(?:ology)?|approach|design|results?|discussion|conclusion|limitations|references|bibliography|acknowledgements?)\s*#*\s*$", re.I)

    def parse(self, document: str, *, content_type: str = "text/plain") -> dict[str, Any]:
        if not isinstance(document, str) or not document.strip():
            raise ValueError("technical document must be non-empty text")
        text = _extract_text(document, content_type)
        lines = text.splitlines()
        title = ""
        for line in lines[:30]:
            candidate = re.sub(r"^\s{0,3}#{1,6}\s*", "", line).strip()
            if candidate and not candidate.lower().startswith(("arxiv:", "doi:", "http")):
                title = candidate[:500]
                break
        sections: list[dict[str, Any]] = []
        current = {"title": "preamble", "text": ""}
        sections.append(current)
        for line in lines:
            heading = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
            if heading:
                current = {"title": heading.group(1).strip()[:180], "text": ""}
                sections.append(current)
            elif self.SECTION_HEADING.match(line):
                current = {"title": self.SECTION_HEADING.match(line).group(1).title(), "text": ""}
                sections.append(current)
            else:
                current["text"] += line + "\n"
            if len(sections) > 250:
                break
        for section in sections:
            section["text"] = section["text"].strip()[:120_000]
            section["paragraphs"] = [p.strip() for p in re.split(r"\n\s*\n", section["text"]) if p.strip()][:500]
        abstract_section = next((s for s in sections if s["title"].strip().lower() == "abstract"), None)
        abstract = abstract_section["text"][:8000] if abstract_section else ""
        if not abstract:
            candidates = [p for s in sections for p in s["paragraphs"] if len(p) >= 80]
            abstract = candidates[0][:3000] if candidates else ""
        reference_section = next((s for s in sections if s["title"].strip().lower() in {"references", "bibliography"}), None)
        references = []
        if reference_section:
            for line in reference_section["text"].splitlines():
                value = line.strip().lstrip("-*• ").strip()
                if value and len(value) > 12:
                    references.append({"target": value[:1024], "label": "bibliographic_reference"})
        if not references:
            doi_urls = re.findall(r"https?://doi\.org/[^\s)]+", text, flags=re.I)
            references = [{"target": item.rstrip(".,;"), "label": "doi_reference"} for item in dict.fromkeys(doi_urls)]
        claims = []
        for section in sections:
            if section["title"].lower() in {"references", "bibliography"}:
                continue
            for paragraph in section["paragraphs"]:
                if len(paragraph) >= 40:
                    claims.append({"section": section["title"], "text": paragraph[:3000]})
                    if len(claims) >= 1000:
                        break
        return {
            "document_type": "technical_paper_or_document",
            "metadata": {"title": title, "date": None, "authors": [], "doi": next(iter(re.findall(r"\b10\.\d{4,9}/[^\s]+", text)), None)},
            "abstract": abstract,
            "sections": sections,
            "claims": claims,
            "references": references[:500],
            "text_excerpt": text[:4000],
            "parser": "native_structured_text",
        }
