"""Bounded multi-language structural source analysis for PIKA.

This module uses conservative regular-expression recognizers over source text.
It does not claim a compiler-grade parse, resolve dependencies, or execute code.
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import re
from pathlib import PurePosixPath
from typing import Any

MAX_BYTES = 300_000
MAX_SYMBOLS = 500
MAX_IMPORTS = 300
MAX_LINES = 20_000

LANGUAGE_BY_SUFFIX = {
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript",
    ".dart": "dart", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".swift": "swift", ".cs": "csharp", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
    ".h": "c", ".hpp": "cpp", ".rb": "ruby", ".php": "php",
    ".sql": "sql", ".html": "html", ".htm": "html", ".css": "css",
}


def _unique(values: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        value = value.strip()[:500]
        if value and value not in seen:
            seen.add(value)
            result.append(value)
            if len(result) >= limit:
                break
    return result


def _patterns(language: str) -> tuple[list[re.Pattern[str]], list[re.Pattern[str]]]:
    declaration: list[str] = []
    imports: list[str] = []
    if language in {"javascript", "typescript"}:
        declaration = [
            r"\b(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)",
            r"\b(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)",
            r"\b(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*=",
            r"\b(?:export\s+)?enum\s+([A-Za-z_$][\w$]*)",
            r"\b(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(",
            r"\b(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(",
        ]
        imports = [r"\bimport\s+(?:[^;]*?\s+from\s+)?[\"']([^\"']+)[\"']", r"\brequire\(\s*[\"']([^\"']+)[\"']\s*\)"]
    elif language == "dart":
        declaration = [r"\b(?:abstract\s+)?class\s+(\w+)", r"\bmixin\s+(\w+)", r"\benum\s+(\w+)", r"\bextension\s+(\w+)"]
        imports = [r"\b(?:import|export|part)\s+[\"']([^\"']+)[\"']"]
    elif language == "go":
        declaration = [r"\bfunc\s+(?:\([^)]*\)\s*)?(\w+)\s*\(", r"\btype\s+(\w+)\s+(?:struct|interface)\b"]
        imports = [r"\bimport\s+(?:\w+\s+)?[\"']([^\"']+)[\"']"]
    elif language == "rust":
        declaration = [r"\b(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(", r"\b(?:pub\s+)?(?:struct|enum|trait|union|mod)\s+(\w+)"]
        imports = [r"\buse\s+([^;]+);"]
    elif language in {"java", "kotlin", "csharp", "swift"}:
        declaration = [
            r"\b(?:(?:public|private|protected|internal|open|final|abstract|sealed|static|partial|data|record|actor)\s+)*(?:class|interface|enum|record|struct|protocol|object|trait|extension|annotation)\s+([A-Za-z_]\w*)",
            r"\b(?:fun|func)\s+([A-Za-z_]\w*)\s*\(",
        ]
        imports = [r"^\s*import\s+(?:static\s+)?([A-Za-z_][\w.*]+)", r"^\s*using\s+([A-Za-z_][\w.]+)\s*;"]
    elif language == "ruby":
        declaration = [r"^\s*class\s+([A-Z]\w*)", r"^\s*module\s+([A-Z]\w*)", r"^\s*def\s+(\w+[!?=]?)"]
        imports = [r"^\s*require(?:_relative)?\s+[\"']([^\"']+)[\"']"]
    elif language == "php":
        declaration = [r"\b(?:class|interface|trait|enum)\s+(\w+)", r"\bfunction\s+([A-Za-z_]\w*)\s*\("]
        imports = [r"\buse\s+([A-Za-z_\\][\w\\]*)\s*;"]
    elif language in {"cpp", "c"}:
        declaration = [r"\b(?:class|struct|enum)\s+(\w+)", r"\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{"]
        imports = [r"^\s*#\s*include\s*[<\"]([^>\"]+)[>\"]"]
    elif language == "sql":
        declaration = [r"\b(?:create\s+(?:or\s+replace\s+)?(?:table|view|index|function|procedure|trigger))\s+([A-Za-z_][\w.]*)"]
    elif language == "html":
        declaration = [r"\bid\s*=\s*[\"']([^\"']+)[\"']"]
    elif language == "css":
        declaration = [r"(?:^|})\s*([.#][A-Za-z_][\w-]*)\s*\{"]
    return [re.compile(x, re.I | re.M) for x in declaration], [re.compile(x, re.I | re.M) for x in imports]


def analyze_source(source: str, relative_path: str, *, repository: str = "", commit: str = "", expected_sha256: str | None = None) -> dict[str, Any]:
    if not isinstance(source, str) or not source:
        raise ValueError("source must be non-empty text")
    raw = source.encode("utf-8", errors="replace")
    if len(raw) > MAX_BYTES:
        raise ValueError("source exceeds the multi-language analysis size limit")
    lines = source.splitlines()
    if len(lines) > MAX_LINES:
        raise ValueError("source exceeds the multi-language line limit")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise ValueError("source SHA-256 does not match acquisition manifest")
    suffix = PurePosixPath(relative_path).suffix.lower()
    language = LANGUAGE_BY_SUFFIX.get(suffix)
    if not language:
        return {
            "path": relative_path, "repository": repository, "commit": commit,
            "language": suffix.lstrip(".") or "unknown", "parse_status": "unsupported_language",
            "sha256": digest, "bytes": len(raw), "source_executed": False, "parser_mode": "heuristic_regex",
            "symbols": [], "imports": [], "metrics": {},
        }
    declarations, import_patterns = _patterns(language)
    symbols: list[dict[str, Any]] = []
    for pattern in declarations:
        for match in pattern.finditer(source):
            name = match.group(1) if match.lastindex else match.group(0)
            line = source.count("\n", 0, match.start()) + 1
            symbols.append({"name": name, "kind": "declaration", "line": line, "evidence": match.group(0)[:300]})
            if len(symbols) >= MAX_SYMBOLS:
                break
        if len(symbols) >= MAX_SYMBOLS:
            break
    imports = []
    for pattern in import_patterns:
        imports.extend(match.group(1) for match in pattern.finditer(source))
    test_file = bool(re.search(r"(^|/)(tests?|spec|specs|testing)(/|$)|(^|/)(test|spec)[^/]*\.[^.]+$|_test\.[^.]+$", relative_path, re.I))
    assertion_patterns = {
        "javascript": r"\b(?:expect|assert|it|test)\s*\(",
        "typescript": r"\b(?:expect|assert|it|test)\s*\(",
        "dart": r"\b(?:expect|test|group)\s*\(",
        "go": r"\bt\.(?:Error|Fatal|Errorf|Fatalf)\s*\(",
        "rust": r"\bassert!?\s*!?\s*\(",
        "java": r"\bassert(?:Equals|True|False|Throws|NotNull)?\s*\(",
        "kotlin": r"\bassert(?:Equals|True|False|Fails)?\s*\(",
        "csharp": r"\bAssert\.(?:That|Equal|True|False|Throws)\s*\(",
        "swift": r"\bXCTAssert\w*\s*\(",
        "ruby": r"\b(?:assert|expect)\s*\(",
        "php": r"\bassert\s*\(",
        "cpp": r"\b(?:assert|EXPECT_[A-Z]+|ASSERT_[A-Z]+)\s*\(",
        "c": r"\bassert\s*\(",
    }
    assertion_count = len(re.findall(assertion_patterns.get(language, r"(?!)"), source))
    return {
        "path": relative_path, "repository": repository, "commit": commit,
        "language": language, "parse_status": "structural_scan_complete",
        "sha256": digest, "bytes": len(raw), "source_executed": False, "parser_mode": "heuristic_regex",
        "symbols": _unique([item["name"] for item in symbols], MAX_SYMBOLS),
        "symbol_evidence": symbols,
        "imports": _unique(imports, MAX_IMPORTS),
        "test_file": test_file,
        "metrics": {
            "lines": len(lines),
            "declarations": len(symbols),
            "imports": len(imports),
            "assertion_like_calls": assertion_count,
            "test_file": test_file,
        },
        "limits": [
            "Conservative text recognizers only; not a compiler-grade parser.",
            "Declaration and import matches may include false positives or miss syntax variants.",
            "No dependency resolution, type checking, build, tests, import, or execution was performed.",
        ],
    }



_LANGUAGE_SUFFIX = {
    "javascript": ".js", "js": ".js", "typescript": ".ts", "ts": ".ts",
    "dart": ".dart", "go": ".go", "rust": ".rs", "java": ".java",
    "kotlin": ".kt", "swift": ".swift", "csharp": ".cs", "c": ".c",
    "cpp": ".cpp", "ruby": ".rb", "php": ".php", "sql": ".sql",
    "html": ".html", "css": ".css",
}
_TREE_SITTER_GRAMMARS = {
    "javascript": "javascript", "js": "javascript", "typescript": "typescript",
    "ts": "typescript", "dart": "dart", "go": "go", "rust": "rust",
    "java": "java", "kotlin": "kotlin", "swift": "swift",
    "csharp": "c_sharp", "c": "c", "cpp": "cpp", "ruby": "ruby",
    "php": "php", "html": "html", "css": "css",
}


class LanguageParserRegistry:
    """Select Python AST, optional Tree-sitter, then explicit regex fallback.

    A small adapter may be injected for deterministic tests or host-specific
    grammar loading. Optional Tree-sitter imports happen only at parse time.
    """

    def __init__(self, tree_sitter_adapter: Any = None) -> None:
        self.tree_sitter_adapter = tree_sitter_adapter

    @staticmethod
    def _python_ast(source: str) -> dict[str, Any]:
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError) as exc:
            return {
                "language": "python", "parse_status": "syntax_error",
                "parse_error": str(exc)[:300], "symbols": [], "imports": [],
                "metrics": {}, "parser_mode": "python_ast",
                "source_executed": False,
            }
        symbols = []
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbols.append({
                    "name": node.name,
                    "kind": "class" if isinstance(node, ast.ClassDef) else "function",
                    "line": int(getattr(node, "lineno", 1)),
                    "line_end": int(getattr(node, "end_lineno", getattr(node, "lineno", 1))),
                    "evidence": (ast.get_source_segment(source, node) or "")[:300],
                })
            elif isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.append("." * (node.level or 0) + (node.module or ""))
        symbols.sort(key=lambda item: (item["line"], item["name"]))
        return {
            "language": "python", "parse_status": "structural_scan_complete",
            "symbols": symbols[:MAX_SYMBOLS], "imports": _unique(imports, MAX_IMPORTS),
            "metrics": {
                "lines": len(source.splitlines()),
                "declarations": len(symbols),
                "classes": sum(item["kind"] == "class" for item in symbols),
                "functions": sum(item["kind"] == "function" for item in symbols),
            },
            "parser_mode": "python_ast", "source_executed": False,
        }

    @staticmethod
    def _tree_sitter_modules(language: str):
        grammar = _TREE_SITTER_GRAMMARS.get(language.lower())
        if not grammar:
            return None
        for module_name in ("tree_sitter_language_pack", "tree_sitter_languages"):
            try:
                module = importlib.import_module(module_name)
            except ImportError:
                continue
            getter = getattr(module, "get_parser", None)
            if callable(getter):
                try:
                    return getter(grammar)
                except Exception:
                    continue
        try:
            grammar_module = importlib.import_module("tree_sitter_" + grammar)
            tree_sitter = importlib.import_module("tree_sitter")
            language_factory = getattr(grammar_module, "language", None)
            if not callable(language_factory):
                return None
            language_object = tree_sitter.Language(language_factory())
            parser_class = tree_sitter.Parser
            try:
                return parser_class(language_object)
            except TypeError:
                parser = parser_class()
                setter = getattr(parser, "set_language", None)
                if callable(setter):
                    setter(language_object)
                    return parser
        except (ImportError, AttributeError, TypeError, ValueError):
            return None
        return None

    @staticmethod
    def _summarize_tree(language: str, source: str, tree: Any) -> dict[str, Any]:
        root = getattr(tree, "root_node", None)
        if root is None:
            raise ValueError("Tree-sitter adapter returned no root_node")
        raw = source.encode("utf-8")
        symbols = []
        imports = []
        declaration_types = {
            "class_declaration", "class_definition", "function_declaration",
            "function_definition", "method_definition", "method_declaration",
            "function_item", "struct_item", "enum_item", "trait_item",
            "interface_declaration", "type_declaration", "record_declaration",
            "module_definition", "protocol_declaration",
        }
        import_types = {
            "import_statement", "import_declaration", "use_declaration",
            "include_statement", "preproc_include", "package_clause",
        }
        stack = [root]
        while stack and len(symbols) < MAX_SYMBOLS:
            node = stack.pop()
            node_type = str(getattr(node, "type", ""))
            start = int(getattr(node, "start_byte", 0))
            end = int(getattr(node, "end_byte", start))
            excerpt = raw[start:min(end, start + 600)].decode("utf-8", errors="replace")
            if node_type in declaration_types:
                name = ""
                for child in getattr(node, "named_children", ()):
                    if getattr(child, "type", "") in {"identifier", "type_identifier", "name", "field_identifier"}:
                        name = raw[int(child.start_byte):int(child.end_byte)].decode("utf-8", errors="replace")
                        break
                if not name:
                    match = re.search(r"[A-Za-z_$][\w$]*", excerpt)
                    name = match.group(0) if match else node_type
                symbols.append({
                    "name": name[:160], "kind": node_type,
                    "line": int(getattr(node, "start_point", (0, 0))[0]) + 1,
                    "evidence": excerpt[:300],
                })
            if node_type in import_types and excerpt.strip():
                imports.append(excerpt.strip()[:300])
            children = list(getattr(node, "named_children", ()))
            stack.extend(reversed(children))
        symbols.sort(key=lambda item: (item["line"], item["name"]))
        return {
            "language": language.lower(), "parse_status": "structural_scan_complete",
            "symbols": symbols, "symbol_evidence": symbols,
            "imports": _unique(imports, MAX_IMPORTS),
            "metrics": {"lines": len(source.splitlines()), "declarations": len(symbols), "imports": len(imports)},
            "parser_mode": "tree_sitter", "source_executed": False,
        }

    def _tree_sitter_parse(self, language: str, source: str) -> dict[str, Any] | None:
        adapter = self.tree_sitter_adapter
        if adapter is None:
            adapter = self._tree_sitter_modules(language)
        if adapter is None:
            return None
        try:
            if callable(getattr(adapter, "parse", None)):
                parsed = adapter.parse(language, source) if self.tree_sitter_adapter is not None else adapter.parse(source.encode("utf-8"))
            elif callable(adapter):
                parsed = adapter(language, source)
            else:
                return None
            if isinstance(parsed, dict):
                result = dict(parsed)
                result["parser_mode"] = "tree_sitter"
                result.setdefault("language", language.lower())
                result.setdefault("source_executed", False)
                return result
            return self._summarize_tree(language, source, parsed)
        except Exception:
            return None

    def parse(self, language: str, source: str) -> dict[str, Any]:
        if not isinstance(language, str) or not language.strip():
            raise ValueError("language must be non-empty text")
        if not isinstance(source, str) or not source:
            raise ValueError("source must be non-empty text")
        raw = source.encode("utf-8", errors="replace")
        if len(raw) > MAX_BYTES or len(source.splitlines()) > MAX_LINES:
            raise ValueError("source exceeds parser size or line limit")
        normalized = language.strip().lower().lstrip(".")
        if normalized in {"python", "py"}:
            return self._python_ast(source)
        parsed = self._tree_sitter_parse(normalized, source)
        if parsed is not None:
            return parsed
        suffix = _LANGUAGE_SUFFIX.get(normalized, "." + normalized[:12])
        result = analyze_source(source, "source" + suffix)
        result["parser_mode"] = "heuristic_regex"
        result["language"] = result.get("language") or normalized
        result["source_executed"] = False
        return result
