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
