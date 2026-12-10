from __future__ import annotations

from core.native_multilang_analyzer import LanguageParserRegistry, analyze_source


def test_python_uses_native_ast_mode():
    result = LanguageParserRegistry().parse("python", "import os\nclass Demo:\n    def run(self):\n        return os.name\n")
    assert result["parser_mode"] == "python_ast"
    assert result["parse_status"] == "structural_scan_complete"
    assert {item["name"] for item in result["symbols"]} == {"Demo", "run"}
    assert result["imports"] == ["os"]


class MockTreeSitterAdapter:
    def parse(self, language, source):
        assert language == "rust"
        assert "fn main" in source
        return {"parse_status": "structural_scan_complete", "symbols": [{"name": "main"}], "metrics": {"declarations": 1}}


def test_optional_tree_sitter_adapter_path_is_reported():
    result = LanguageParserRegistry(tree_sitter_adapter=MockTreeSitterAdapter()).parse("rust", "fn main() {}")
    assert result["parser_mode"] == "tree_sitter"
    assert result["symbols"][0]["name"] == "main"


def test_regex_fallback_is_explicit_for_multiple_languages():
    registry = LanguageParserRegistry()
    cases = {
        "javascript": ("export function greet() {}", "greet"),
        "dart": ("class Welcome {}", "Welcome"),
        "go": ("func Serve() {}", "Serve"),
        "rust": ("pub fn execute() {}", "execute"),
    }
    for language, (source, expected) in cases.items():
        result = registry.parse(language, source)
        assert result["parser_mode"] == "heuristic_regex"
        assert expected in result["symbols"]


def test_legacy_analyzer_tags_heuristic_mode():
    result = analyze_source("class Sample {}", "sample.js")
    assert result["parser_mode"] == "heuristic_regex"
