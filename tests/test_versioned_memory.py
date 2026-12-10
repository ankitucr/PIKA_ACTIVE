from __future__ import annotations

import hashlib

import pytest

from core.memory.version_registry import MemoryVersionError, MemoryVersionRegistry
from core.self_awareness.uncertainty_ledger import UncertaintyLedger
from memory.manager import MemoryManager


def test_windows_source_path_is_pinned_as_posix_and_staleness_is_auditable(tmp_path):
    memory = MemoryManager(tmp_path / "data" / "memory.json")
    ledger = UncertaintyLedger(tmp_path / "PIKA_KNOWLEDGE" / "UNCERTAINTY_LEDGER.jsonl")
    registry = MemoryVersionRegistry(memory, root=tmp_path, uncertainty_ledger=ledger)

    original = b"def answer():\n    return 1\n"
    changed = b"def answer():\n    return 2\n"
    original_sha = hashlib.sha256(original).hexdigest()
    changed_sha = hashlib.sha256(changed).hexdigest()
    ledger.record_belief({
        "belief_id": "belief-1",
        "source_sha256": original_sha,
        "claim": "answer returns one",
    })
    memory.remember_lesson({
        "memory_id": "lesson-1",
        "source_sha256": original_sha,
        "title": "Pinned implementation lesson",
    })

    pinned = registry.pin_source(
        "lesson-1",
        {
            "path": r"src\pkg\answer.py",
            "content": original,
            "commit": "abc123",
            "symbol": "answer",
            "trust_status": "UNVERIFIED",
        },
    )
    assert pinned["source"]["path"] == "src/pkg/answer.py"
    assert pinned["source"]["sha256"] == original_sha
    assert pinned["source"]["commit"] == "abc123"

    assert registry.detect_stale({r"src\pkg\answer.py": changed_sha}) == ["lesson-1"]
    assert registry.mark_stale(["lesson-1", "lesson-1"]) == 1
    assert registry.current_records()["lesson-1"]["status"] == "STALE"
    assert ledger.snapshot()["stale_belief_count"] == 1

    # The stale lesson is not returned for active reuse, but remains auditable.
    assert memory.retrieve("", limit=20)["lessons"] == []
    assert memory.retrieve_history("lessons")["lessons"][0]["memory_id"] == "lesson-1"
    assert len(registry.history("lesson-1")) == 2

    revalidated = registry.revalidate(
        "lesson-1",
        {
            "path": "src/pkg/answer.py",
            "content": changed,
            "evidence_status": "REVIEWED_SOURCE",
        },
    )
    assert revalidated["previous_source_sha256"] == original_sha
    assert registry.current_records()["lesson-1"]["status"] == "ACTIVE"
    assert registry.current_records()["lesson-1"]["source"]["sha256"] == changed_sha
    assert len(registry.history("lesson-1")) == 3
    assert registry.summary()["stale"] == 0


@pytest.mark.parametrize("path", ["../escape.py", "/absolute/file.py", r"C:\work\file.py", ""])
def test_version_registry_rejects_ambiguous_or_escaping_paths(tmp_path, path):
    registry = MemoryVersionRegistry(MemoryManager(tmp_path / "memory.json"), root=tmp_path)
    with pytest.raises(MemoryVersionError):
        registry.pin_source(
            "bad-path",
            {"path": path, "sha256": "a" * 64},
        )


def test_source_change_notification_is_idempotent(tmp_path):
    memory = MemoryManager(tmp_path / "memory.json")
    registry = MemoryVersionRegistry(memory, root=tmp_path)
    old_sha = hashlib.sha256(b"old").hexdigest()
    new_sha = hashlib.sha256(b"new").hexdigest()
    registry.pin_source("m1", {"path": "core/unit.py", "sha256": old_sha})

    first = registry.invalidate_sources({"core/unit.py": new_sha})
    second = registry.invalidate_sources({"core/unit.py": new_sha})
    assert first["detected"] == ["m1"]
    assert first["marked"] == 1
    assert second["detected"] == []
    assert second["marked"] == 0
