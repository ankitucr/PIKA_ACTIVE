"""Untrusted synthesis proposals and deterministic verification adapters.

The optional local SLM adapter is deliberately lazy. Importing this package or
using the default native provider never imports, probes, or contacts Ollama.
"""
from .provider import (
    CompositeSynthesisProvider,
    NativeRuleSynthesisProvider,
    SynthesisProvider,
    build_synthesis_provider,
)
from .patch_validator import PatchValidator


def __getattr__(name: str):
    if name == "OllamaSynthesisProvider":
        from .ollama_provider import OllamaSynthesisProvider
        return OllamaSynthesisProvider
    raise AttributeError(name)


__all__ = [
    "CompositeSynthesisProvider",
    "NativeRuleSynthesisProvider",
    "SynthesisProvider",
    "build_synthesis_provider",
    "OllamaSynthesisProvider",
    "PatchValidator",
]
