from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.native_reasoning import NativeReasoningEngine
from core.native_symbolic_reasoning import NativeReasoningEngine as SymbolicReasoningEngine
from core.self_awareness.uncertainty_ledger import UncertaintyLedger, UncertaintyLedgerError


def test_beliefs_unknowns_and_contradictions_are_durable_and_verifiable(tmp_path):
    ledger = UncertaintyLedger(tmp_path / "uncertainty.jsonl")
    belief = ledger.record_belief({
        "claim": "parser accepts syntax X",
        "source_sha256": "a" * 64,
        "provenance": {"source": "test_fixture"},
    })
    unknown = ledger.record_unknown("unknown parser behavior", {"question": "does X parse?"})
    contradiction = ledger.record_contradiction(
        "parser accepts X", "parser rejects X", {"sources": ["a", "b"]}
    )

    report = ledger.verify_journal()
    snapshot = ledger.snapshot()
    assert report["valid"] is True
    assert report["entries"] == 3
    assert snapshot["beliefs"][0]["belief_id"] == belief["belief_id"]
    assert snapshot["unresolved_unknowns"][0]["unknown_id"] == unknown["unknown_id"]
    assert snapshot["unresolved_contradictions"][0]["contradiction_id"] == contradiction["contradiction_id"]


def test_resolution_appends_provenance_without_rewriting_both_sides(tmp_path):
    path = tmp_path / "uncertainty.jsonl"
    ledger = UncertaintyLedger(path)
    conflict = ledger.record_contradiction("claim A", "claim B", {"source": "two reports"})
    before = path.read_text(encoding="utf-8")
    resolved = ledger.resolve(
        conflict["contradiction_id"],
        {"source": "independent reproduction", "decision": "claim A supported"},
    )
    after = path.read_text(encoding="utf-8")

    assert after.startswith(before)
    assert resolved["resolved"] is True
    rows = [json.loads(line) for line in after.splitlines()]
    assert [row["event_type"] for row in rows] == ["contradiction", "resolution"]
    assert rows[0]["payload"]["left"] == "claim A"
    assert rows[0]["payload"]["right"] == "claim B"
    assert rows[1]["payload"]["evidence"]["source"] == "independent reproduction"
    assert ledger.snapshot()["unresolved_contradictions"] == []


def test_mark_stale_appends_stale_event_and_preserves_original_belief(tmp_path):
    path = tmp_path / "uncertainty.jsonl"
    ledger = UncertaintyLedger(path)
    digest = "b" * 64
    belief = ledger.record_belief({"claim": "local symbol exists", "source_sha256": digest})
    before = path.read_text(encoding="utf-8")

    assert ledger.mark_stale(digest) == 1
    after = path.read_text(encoding="utf-8")
    assert after.startswith(before)
    assert ledger.snapshot()["stale_belief_count"] == 1
    assert ledger.snapshot()["beliefs"] == []
    assert json.loads(after.splitlines()[0])["payload"]["belief_id"] == belief["belief_id"]


def test_corrupt_journal_fails_closed_and_refuses_append(tmp_path):
    path = tmp_path / "uncertainty.jsonl"
    ledger = UncertaintyLedger(path)
    ledger.record_unknown("first unknown", {})
    path.write_text('{"broken":true}\n', encoding="utf-8")
    assert ledger.verify_journal()["valid"] is False
    with pytest.raises(UncertaintyLedgerError):
        ledger.record_unknown("second unknown", {})


def test_parallel_appends_keep_one_valid_hash_chain(tmp_path):
    ledger = UncertaintyLedger(tmp_path / "uncertainty.jsonl")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: ledger.record_unknown(f"concept-{i}", {"index": i}), range(40)))
    report = ledger.verify_journal()
    assert report["valid"] is True
    assert report["entries"] == 40
    assert len(ledger.snapshot()["unresolved_unknowns"]) == 40


def test_native_reasoners_persist_beliefs_contradictions_and_unknowns(tmp_path):
    ledger = UncertaintyLedger(tmp_path / "uncertainty.jsonl")
    graph = NativeReasoningEngine(uncertainty_ledger=ledger)
    graph_result = graph.reason([
        {"subject": "module_a", "predicate": "depends_on", "object": "module_b", "polarity": "positive"},
        {"subject": "module_a", "predicate": "depends_on", "object": "module_b", "polarity": "negative"},
    ])
    assert graph_result["success"] is True
    assert ledger.snapshot()["beliefs"]
    assert ledger.snapshot()["unresolved_contradictions"]

    symbolic = SymbolicReasoningEngine(uncertainty_ledger=ledger)
    symbolic_result = symbolic.reason(
        question="Does unknown_component support feature_y?",
        facts=[],
    )
    assert symbolic_result["success"] is True
    assert any(
        item["concept"] == "Does unknown_component support feature_y?"
        for item in ledger.snapshot()["unresolved_unknowns"]
    )


def test_symlink_journal_is_rejected_when_supported(tmp_path):
    target = tmp_path / "real.jsonl"
    target.write_text("", encoding="utf-8")
    link = tmp_path / "linked.jsonl"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this host")
    ledger = UncertaintyLedger(link)
    assert ledger.verify_journal()["valid"] is False
