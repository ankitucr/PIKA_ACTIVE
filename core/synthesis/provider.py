from __future__ import annotations

import abc
import difflib
import hashlib
from pathlib import Path
from typing import Any, Iterable

from core.native_evolution import _replace_none_comparison
from core.native_repair_generator import NativeRepairCandidateGenerator
from .test_generator import build_reproduction_test


class SynthesisProvider(abc.ABC):
    """Provider contract. Outputs are proposals only and must never write source."""

    name = "abstract"

    @abc.abstractmethod
    def generate_patch(self, request: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    @abc.abstractmethod
    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def available(self) -> bool:
        return True


class NativeRuleSynthesisProvider(SynthesisProvider):
    """Reviewed deterministic transformations, never arbitrary code generation."""

    name = "pika-native-rules"

    def __init__(self, workspace_root: str | Path | None = None) -> None:
        self.repair_generator = NativeRepairCandidateGenerator(
            workspace_root=workspace_root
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
        path = request.get("target")
        source = request.get("baseline_source")
        rule = request.get("rule_id")
        if not isinstance(path, str) or not isinstance(source, str):
            return {"success": False, "error": "target_and_baseline_source_required"}
        try:
            if rule == "none_comparison_identity_v1":
                candidate, edit_count = _replace_none_comparison(source)
            elif rule in {"literal_replacement_v1", "evidence_bound_replacement_v1"}:
                spec = request.get("patch_spec")
                if not isinstance(spec, dict):
                    raise ValueError("patch_spec_required")
                before, after = spec.get("before"), spec.get("after")
                if (not isinstance(before, str) or not before or len(before) > 2000
                        or not isinstance(after, str) or not after or len(after) > 2000):
                    raise ValueError("patch_spec_text_invalid")
                count = source.count(before)
                if count != 1:
                    raise ValueError("replacement_must_match_exactly_once")
                candidate = source.replace(before, after, 1)
                edit_count = 1
            elif rule == "syntax_repair_v1":
                proposed = request.get("proposed_source", source)
                if not isinstance(proposed, str) or len(proposed.encode("utf-8")) > 500_000:
                    raise ValueError("bounded_proposed_source_required")
                try:
                    import ast
                    ast.parse(proposed, filename=path)
                    candidate, edit_count = proposed, 1
                except SyntaxError as exc:
                    corrected = self.repair_generator._repair_missing_compound_colon(proposed, exc)
                    if corrected is None:
                        delimiter = self.repair_generator._repair_missing_closing_delimiter(proposed, exc)
                        if delimiter is None:
                            raise ValueError("no_reviewed_syntax_repair_matched") from exc
                        candidate, _closer = delimiter
                    else:
                        candidate = corrected
                    edit_count = 1
            else:
                return {"success": False, "error": "no_reviewed_native_rule_matches"}
        except (ValueError, SyntaxError, TypeError) as exc:
            return {"success": False, "error": str(exc)[:300], "provider": self.name}

        base_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
        candidate_sha = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        if candidate_sha == base_sha:
            return {"success": False, "error": "candidate_is_identical_to_baseline"}
        return {
            "success": True,
            "provider": self.name,
            "generation_mode": "deterministic_reviewed_rule",
            "target": path,
            "baseline_sha256": base_sha,
            "candidate_sha256": candidate_sha,
            "candidate_source": candidate,
            "diff": self._diff(path, source, candidate),
            "edit_count": edit_count,
            "trust": "UNTRUSTED_SYNTHESIS_PROPOSAL",
            "source_written": False,
            "tests_bypassed": False,
            "fitness_bypassed": False,
        }

    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            result = build_reproduction_test(request)
        except (ValueError, TypeError, SyntaxError) as exc:
            return {"success": False, "error": str(exc)[:300], "provider": self.name}
        return {"success": True, "provider": self.name, **result}


class CompositeSynthesisProvider(SynthesisProvider):
    """Ordered router. A provider result remains untrusted regardless of origin."""

    name = "composite"

    def __init__(self, providers: Iterable[SynthesisProvider]) -> None:
        self.providers = tuple(providers)
        if not self.providers:
            raise ValueError("at least one synthesis provider is required")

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
        }

    def generate_patch(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._route("generate_patch", request)

    def generate_tests(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._route("generate_tests", request)
