"""Deterministic RFC text and normative-language parser."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "nav"}:
            self.hidden += 1
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav"} and self.hidden:
            self.hidden -= 1
        if tag in {"p", "div", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def _plain(text: str) -> str:
    if "<html" in text[:1000].lower() or "<body" in text[:1000].lower():
        parser = _Text()
        parser.feed(text)
        text = "\n".join(parser.parts)
    return re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n").replace("\r", "\n"))


class RFCIngestor:
    """Extract RFC metadata, numbered sections, normative requirements, and links."""

    NORMATIVE = re.compile(r"\b(MUST NOT|SHOULD NOT|MUST|SHOULD|MAY|REQUIRED|RECOMMENDED|OPTIONAL)\b", re.I)
    CROSS_REFERENCE = re.compile(r"\b(?:RFC\s+\d{1,6}|Section\s+\d+(?:\.\d+)*)\b", re.I)

    def parse(self, document: str) -> dict[str, Any]:
        if not isinstance(document, str) or not document.strip():
            raise ValueError("RFC document must be non-empty text")
        text = _plain(document)
        lines = text.splitlines()
        head = "\n".join(lines[:80])
        number_match = re.search(r"(?im)^\s*(?:Request for Comments:\s*|RFC\s+)(\d{1,6})\b", head)
        title_match = re.search(r"(?im)^\s*Title:\s*(.+)$", head)
        date_match = re.search(r"(?im)^\s*Date:\s*(.+)$", head)
        status_match = re.search(r"(?im)^\s*(?:Category|Status of This Memo):\s*(.+)$", head)
        authors = re.findall(r"(?im)^\s*Author(?:s)?:\s*(.+)$", head)
        sections: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for line in lines:
            match = re.match(r"^\s*(\d+(?:\.\d+){0,5}\.?)\s{1,8}([A-Z][^\n]{1,180})\s*$", line)
            if match:
                current = {"number": match.group(1), "title": match.group(2).strip(), "text": ""}
                sections.append(current)
            elif current is not None:
                current["text"] += line + "\n"
            if len(sections) >= 400:
                break
        for section in sections:
            section["text"] = section["text"].strip()[:120_000]
            section["normative_requirements"] = [
                {"keyword": match.group(1).upper(), "text": line.strip()[:1200]}
                for line in section["text"].splitlines()
                if (match := self.NORMATIVE.search(line))
            ][:500]
        requirements = [
            {**item, "section": section["number"], "section_title": section["title"]}
            for section in sections
            for item in section.get("normative_requirements", [])
        ][:1000]
        references = []
        seen = set()
        for match in self.CROSS_REFERENCE.finditer(text):
            target = match.group(0)
            key = target.lower()
            if key not in seen:
                seen.add(key)
                references.append({"target": target, "label": "cross_reference"})
        return {
            "document_type": "rfc",
            "metadata": {
                "rfc_number": int(number_match.group(1)) if number_match else None,
                "title": title_match.group(1).strip()[:500] if title_match else (lines[0].strip()[:500] if lines else ""),
                "date": date_match.group(1).strip()[:128] if date_match else None,
                "category_or_status": status_match.group(1).strip()[:160] if status_match else None,
                "authors": [item.strip()[:240] for item in authors[:20]],
            },
            "sections": sections,
            "normative_requirements": requirements,
            "references": references[:500],
            "text_excerpt": text[:4000],
            "parser": "native_rfc_text",
        }
