from __future__ import annotations

import abc
import difflib
import hashlib
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from .ast_catalog import AstTransformCatalog
from .pattern_synthesizer import NativePatternSynthesizer
from .test_generator import build_reproduction_test


class SynthesisProvider(abc.ABC):
    """Provider-neutral proposal interface. Implementations cannot write live source."""

    name = "abstract"
    synthesis_mode = "native"
    external_ai_bypassed = True

    @abc.abstractmethod
    def generate_patch(self, request: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def available(self) -> bool:
        return True


class NativeRuleSynthesisProvider(SynthesisProvider):
    """Native-only AST synthesis from reviewed transformations and verified patterns."""

    name = "pika-native-rules"
    synthesis_mode = "native"
    external_ai_bypassed = True

    def __init__(self, workspace_root: str | Path | None = None) -> None:
        self.workspace_root = Path(workspace_root or Path.cwd()).expanduser().resolve()
        self.catalog = AstTransformCatalog(self.workspace_root / "workspace")
        self.pattern_synthesizer = NativePatternSynthesizer(
            self.workspace_root, catalog=self.catalog
        )

    @staticmethod
    def _diff(path: str, baseline: str, candidate: str) -> str:
        return "".join(difflib.unified_diff(
            baseline.splitlines(keepends=True),
            candidate.splitlines(keepends=True),
            fromfile=f"baseline/{path}",
            tofile=f"candidate/{path}",
        ))

    def generate_patch(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return {"success": False, "error": "request_must_be_object"}
        path, source = request.get("target"), request.get("baseline_source")
        if not isinstance(path, str) or not isinstance(source, str):
            return {"success": False, "error": "target_and_baseline_source_required"}
        selected = request.get("rule_id")
        ranked_pattern = None
        try:
            if isinstance(selected, str) and selected in self.catalog.RULES:
                transformed = self.catalog.apply(source, selected, request)
            else:
                candidates = self.pattern_synthesizer.synthesize(request)
                if not candidates:
                    return {"success": False, "error": "no_verified_native_structural_pattern_matches"}
                ranked_pattern = candidates[0]
                selected = ranked_pattern["rule_id"]
                transformed = {
                    "candidate_source": ranked_pattern["candidate_source"],
                    "edit_count": ranked_pattern["edit_count"],
                    "rule_id": selected,
                }
            candidate = transformed["candidate_source"]
        except (ValueError, SyntaxError, TypeError, RecursionError) as exc:
            return {"success": False, "error": str(exc)[:300], "provider": self.name,
                    "synthesis_mode": "native", "external_ai_bypassed": True}
        base_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
        candidate_sha = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        if candidate_sha == base_sha:
            return {"success": False, "error": "candidate_is_identical_to_baseline"}
        try:
            import ast
            ast.parse(candidate, filename=path)
        except (SyntaxError, ValueError) as exc:
            return {"success": False, "error": f"native_ast_validation_failed:{type(exc).__name__}"}
        return {
            "success": True,
            "provider": self.name,
            "generation_mode": "native_ast_catalog" if ranked_pattern is None else "verified_structural_pattern",
            "target": path,
            "rule_id": selected,
            "baseline_sha256": base_sha,
            "candidate_sha256": candidate_sha,
            "candidate_source": candidate,
            "diff": self._diff(path, source, candidate),
            "edit_count": transformed.get("edit_count", 1),
            "pattern_evidence": ranked_pattern,
            "trust": "UNTRUSTED_SYNTHESIS_PROPOSAL",
            "source_written": False,
            "tests_bypassed": False,
            "fitness_bypassed": False,
            "synthesis_mode": "native",
            "external_ai_bypassed": True,
        }

    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            result = build_reproduction_test(request)
        except (ValueError, TypeError, SyntaxError, RecursionError) as exc:
            return {"success": False, "error": str(exc)[:300], "provider": self.name,
                    "synthesis_mode": "native", "external_ai_bypassed": True}
        return {
            "success": True,
            "provider": self.name,
            **result,
            "synthesis_mode": "native",
            "external_ai_bypassed": True,
        }


class CompositeSynthesisProvider(SynthesisProvider):
    """Explicit opt-in router. Every provider result remains untrusted data."""

    name = "composite"

    def __init__(self, providers: Iterable[SynthesisProvider]) -> None:
        self.providers = tuple(providers)
        if not self.providers:
            raise ValueError("at least one synthesis provider is required")
        self.synthesis_mode = (
            "external-opt-in"
            if any(not isinstance(item, NativeRuleSynthesisProvider) for item in self.providers)
            else "native"
        )
        self.external_ai_bypassed = self.synthesis_mode == "native"

    def available(self) -> bool:
        return any(provider.available() for provider in self.providers)

    def _route(self, method: str, request: dict[str, Any]) -> dict[str, Any]:
        failures = []
        for provider in self.providers:
            try:
                if not provider.available():
                    failures.append({"provider": provider.name, "error": "unavailable"})
                    continue
                result = getattr(provider, method)(request)
                if isinstance(result, dict) and result.get("success") is True:
                    return {
                        **result,
                        "provider": provider.name,
                        "trust": "UNTRUSTED_SYNTHESIS_PROPOSAL",
                        "provider_output_is_data_only": True,
                        "synthesis_mode": getattr(provider, "synthesis_mode", self.synthesis_mode),
                        "external_ai_bypassed": getattr(provider, "external_ai_bypassed", False),
                    }
                failures.append({
                    "provider": provider.name,
                    "error": str(result.get("error", "invalid_provider_result"))[:300]
                    if isinstance(result, dict) else "invalid_provider_result",
                })
            except Exception as exc:
                failures.append({"provider": provider.name, "error": type(exc).__name__})
        return {
            "success": False,
            "error": "no_provider_produced_a_valid_proposal",
            "provider_failures": failures[:10],
            "source_written": False,
            "synthesis_mode": self.synthesis_mode,
            "external_ai_bypassed": self.external_ai_bypassed,
        }

    def generate_patch(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._route("generate_patch", request)

    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._route("generate_tests", request)


def build_synthesis_provider(
    *,
    workspace_root: str | Path | None = None,
    allow_external_synthesis: bool = False,
    external_provider: SynthesisProvider | None = None,
) -> SynthesisProvider:
    """Build native-first. Ollama is imported only after an explicit opt-in."""
    native = NativeRuleSynthesisProvider(workspace_root=workspace_root)
    if not allow_external_synthesis:
        return native
    if external_provider is None:
        # Deliberately local and lazy: this import cannot occur on the default path.
        from .ollama_provider import OllamaSynthesisProvider
        external_provider = OllamaSynthesisProvider()
    if not isinstance(external_provider, SynthesisProvider):
        raise TypeError("external_provider must implement SynthesisProvider")
    return CompositeSynthesisProvider([external_provider, native])
