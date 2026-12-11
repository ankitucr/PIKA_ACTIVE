from core.native_multilang_analyzer import LanguageParserRegistry


def test_parser_registry_exposes_explicit_mode():
    parser = LanguageParserRegistry()
    result = parser.parse("javascript", "export class Sample {}")
    assert result["parser_mode"] in {"tree_sitter", "heuristic_regex"}
    assert result["language"] == "javascript"
    assert result["source_executed"] is False


def test_python_parser_mode_is_ast():
    parser = LanguageParserRegistry()
    result = parser.parse("python", "class Example:\\n    pass\\n")
    assert result["parser_mode"] == "python_ast"

def test_extractor_delegates_multilanguage_parse_to_registry(tmp_path, monkeypatch):
    import hashlib
    from core import native_knowledge_extractor as extractor_module

    calls = []
    original = LanguageParserRegistry.parse

    def observed(self, language, source):
        calls.append((language, source))
        return original(self, language, source)

    monkeypatch.setattr(LanguageParserRegistry, "parse", observed)
    source = tmp_path / "sample.js"
    source.write_text("export class Sample {}", encoding="utf-8")
    record = extractor_module._analyze_file(
        source, "sample.js", "owner/repo", "abc", "MIT"
    )
    assert calls and calls[0][0] == "javascript"
    assert record["parser_mode"] in {"tree_sitter", "heuristic_regex"}
    assert record["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
