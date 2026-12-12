import hashlib
import json
from pathlib import Path

import pytest

from core.memory.concept_graph import AssociativeConceptGraph
from core.native_knowledge_extractor import (
    NativeEngineeringKnowledgeExtractor,
    _analyze_file,
)
from core.native_multilang_analyzer import LanguageParserRegistry


def test_parser_registry_exposes_explicit_modes():
    parser = LanguageParserRegistry()
    result = parser.parse("javascript", "export class Sample {}")
    assert result["parser_mode"] in {"tree_sitter", "heuristic_regex"}
    assert result["language"] == "javascript"
    assert result["source_executed"] is False


def test_python_source_keeps_ast_parser_mode(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text("class Example:\\n    pass\\n", encoding="utf-8")
    result = _analyze_file(source, "src/sample.py", "owner/repo", "abc", "MIT")
    assert result["parser_mode"] == "python_ast"
    assert result["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("relative", "language", "source"),
    [
        ("src/app.js", "javascript", "export class JsService {}"),
        ("src/types.ts", "typescript", "export interface UserRecord {}"),
        ("src/server.go", "go", "func StartServer() {}"),
        ("src/lib.rs", "rust", "pub struct RuntimeState {}"),
        ("src/app.dart", "dart", "class FlutterService {}"),
    ],
)
def test_extractor_fallback_parser_routes_supported_languages(
    tmp_path, monkeypatch, relative, language, source
):
    monkeypatch.setattr(
        LanguageParserRegistry, "_tree_sitter_modules",
        staticmethod(lambda selected_language: None),
    )
    path = tmp_path / Path(relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    record = _analyze_file(path, relative, "owner/repo", "abc", "MIT")
    assert record["language"] == language
    assert record["parser_mode"] == "heuristic_regex"
    assert record["path"] == relative
    assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert record["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"


def test_extractor_uses_mocked_tree_sitter_parser(tmp_path, monkeypatch):
    class FakeParser:
        def parse(self, raw_source):
            assert isinstance(raw_source, bytes)
            return {
                "language": "javascript",
                "parse_status": "structural_scan_complete",
                "symbols": ["Widget"],
                "symbol_evidence": [{"name": "Widget", "kind": "class", "line": 1}],
                "imports": [],
                "metrics": {"declarations": 1},
            }

    monkeypatch.setattr(
        LanguageParserRegistry, "_tree_sitter_modules",
        staticmethod(lambda selected_language: FakeParser()),
    )
    path = tmp_path / "Widget.js"
    path.write_text("export class Widget {}", encoding="utf-8")
    record = _analyze_file(path, "src/Widget.js", "owner/repo", "abc", "MIT")
    assert record["parser_mode"] == "tree_sitter"
    assert record["symbols"] == ["Widget"]
    assert record["path"] == "src/Widget.js"
    assert record["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"


def test_repository_extraction_preserves_parser_provenance_in_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(
        LanguageParserRegistry, "_tree_sitter_modules",
        staticmethod(lambda selected_language: None),
    )

    class Versions:
        stale_ids = set()

        def current_records(self):
            return {item_id: {"status": "STALE"}
                    for item_id in self.stale_ids}

    root = tmp_path
    source_rel = "src/café.js"
    repo_dir = root / "data" / "github_code_corpus" / "owner" / "repo"
    source = repo_dir / Path(source_rel)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("export class CaféComponent {}", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    registry_path = root / "data" / "pika_native_git_registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(json.dumps({
        "repositories": {
            "owner/repo": {
                "commit": "abc123",
                "license_id": "MIT",
                "files": [{"path": source_rel, "sha256": digest}],
            }
        }
    }, ensure_ascii=False), encoding="utf-8")

    versions = Versions()
    graph = AssociativeConceptGraph(
        root / "data" / "concepts.json", version_registry=versions
    )
    extractor = NativeEngineeringKnowledgeExtractor(root, concept_graph=graph)
    report = extractor.extract_repository("owner/repo")

    assert report["success"] is True
    file_record = report["files"][0]
    assert file_record["path"] == source_rel
    assert file_record["sha256"] == digest
    assert file_record["parser_mode"] == "heuristic_regex"
    assert file_record["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"

    item_id = f"repo:owner/repo:abc123:{source_rel}"
    recalled = graph.recall("javascript", top_k=5)
    match = next(row for row in recalled if row["item_id"] == item_id)
    stored = json.loads(match["text"])
    assert match["source_path"] == "src/café.js"
    assert match["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
    assert stored["parser_mode"] == "heuristic_regex"
    assert stored["sha256"] == digest
    assert stored["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"

    versions.stale_ids.add(item_id)
    assert all(row["item_id"] != item_id for row in graph.recall("javascript"))
    audit = graph.recall("javascript", include_stale=True)
    stale_match = next(row for row in audit if row["item_id"] == item_id)
    assert stale_match["staleness"] == "STALE"
    assert stale_match["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"


def test_extractor_legacy_zero_argument_constructor():
    extractor = NativeEngineeringKnowledgeExtractor()
    assert extractor.root.is_dir()
    assert extractor.concept_graph is None
    assert extractor.parser_registry is not None



def test_python_and_tree_sitter_delegation_preserve_graph_provenance(tmp_path, monkeypatch):
    calls = []
    original_parse = LanguageParserRegistry.parse

    class FakeParser:
        def parse(self, raw_source):
            assert isinstance(raw_source, bytes)
            return {
                "language": "javascript",
                "parse_status": "structural_scan_complete",
                "parser_mode": "tree_sitter",
                "symbols": ["Widget"],
                "symbol_evidence": [{"name": "Widget", "kind": "class", "line": 1}],
                "imports": [],
                "metrics": {"declarations": 1},
            }

    def modules(language):
        return FakeParser() if language == "javascript" else None

    monkeypatch.setattr(LanguageParserRegistry, "_tree_sitter_modules", staticmethod(modules))

    def observed_parse(self, language, source):
        calls.append(language)
        return original_parse(self, language, source)

    monkeypatch.setattr(LanguageParserRegistry, "parse", observed_parse)

    root = tmp_path
    repo_dir = root / "data" / "github_code_corpus" / "owner" / "repo"
    sources = {
        "src/core.py": "class Engine:\\n    pass\\n",
        "src/widget.js": "export class Widget {}",
    }
    manifest_files = []
    expected = {}
    for relative, body in sources.items():
        path = repo_dir / Path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        expected[relative] = digest
        manifest_files.append({"path": relative, "sha256": digest})

    registry_path = root / "data" / "pika_native_git_registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(json.dumps({
        "repositories": {"owner/repo": {
            "commit": "commit63", "license_id": "MIT", "files": manifest_files,
        }}
    }), encoding="utf-8")

    class Versions:
        stale_ids = set()

        def current_records(self):
            return {key: {"status": "STALE"} for key in self.stale_ids}

    versions = Versions()
    graph = AssociativeConceptGraph(root / "data" / "graph.json", version_registry=versions)
    extractor = NativeEngineeringKnowledgeExtractor(root, concept_graph=graph)
    report = extractor.extract_repository("owner/repo")

    assert report["success"] is True
    assert set(calls) == {"python", "javascript"}
    by_path = {row["path"]: row for row in report["files"]}
    assert by_path["src/core.py"]["parser_mode"] == "python_ast"
    assert by_path["src/widget.js"]["parser_mode"] == "tree_sitter"

    for relative, row in by_path.items():
        language = "python" if relative.endswith(".py") else "javascript"
        item_id = f"repo:owner/repo:commit63:{relative}"
        recalled = graph.recall(language, top_k=10)
        match = next(item for item in recalled if item["item_id"] == item_id)
        stored = json.loads(match["text"])
        assert match["source_path"] == relative
        assert stored["path"] == relative
        assert stored["sha256"] == expected[relative]
        assert stored["parser_mode"] == row["parser_mode"]
        assert match["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
        assert stored["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"

        versions.stale_ids.add(item_id)
        assert all(item["item_id"] != item_id for item in graph.recall(language))
        audit = graph.recall(language, include_stale=True)
        historical = next(item for item in audit if item["item_id"] == item_id)
        assert historical["staleness"] == "STALE"
