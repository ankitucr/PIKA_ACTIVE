from core.memory.concept_graph import AssociativeConceptGraph


class Registry:
    def __init__(self, status):
        self.status = status

    def current_records(self):
        return {"m-stale": {"status": self.status}}


def test_indirect_recall_and_cycle_safety(tmp_path):
    graph = AssociativeConceptGraph(tmp_path / "graph.json")
    graph.ingest_item("failure-1", "database deadlock recovery failure", ["deadlock", "recovery"])
    graph.ingest_item("failure-2", "transaction retry strategy", ["retry", "transaction"])
    graph.link_concepts("recovery", "retry")
    graph.link_concepts("retry", "recovery")
    graph.link_concepts("transaction", "deadlock")
    rows = graph.recall("deadlock", max_hops=3)
    assert rows and rows[0]["item_id"] == "failure-1"
    assert any(row["item_id"] == "failure-2" for row in rows)
    assert all(row["hop_distance"] is None or row["hop_distance"] <= 3 for row in rows)


def test_stale_filter_and_audit_mode(tmp_path):
    graph = AssociativeConceptGraph(tmp_path / "graph.json", version_registry=Registry("STALE"))
    graph.ingest_item("old", "legacy credential failure", ["credential"], memory_id="m-stale")
    assert graph.recall("credential") == []
    rows = graph.recall("credential", include_stale=True)
    assert rows[0]["staleness"] == "STALE"


def test_persistence_and_utf8_posix_path(tmp_path):
    path = tmp_path / "gráph.json"
    graph = AssociativeConceptGraph(path)
    graph.ingest_item("unicode", "Prayagraj résumé naïve", ["unicode", "résumé"],
                      source_path="src\\café.py",
                      trust_status="OBSERVED_NOT_YET_VERIFIED_FOR_REUSE")
    restored = AssociativeConceptGraph(path)
    row = restored.recall("résumé")[0]
    assert row["source_path"] == "src/café.py"
    assert row["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"



def test_sync_from_runtime_indexes_failures_claims_and_uncertainty(tmp_path):
    class Memory:
        def retrieve_history(self):
            return {
                "failures": [{"id": "failure-7", "summary": "socket reconnect failed",
                              "memory_id": "failure-memory"}],
                "lessons": [{"id": "lesson-3", "summary": "bounded retry backoff"}],
                "knowledge": [],
                "episodes": [],
                "skills": [],
            }

    class Ledger:
        def _rows(self):
            return [{
                "sequence": 1,
                "event_type": "belief",
                "payload": {"belief_id": "belief-1", "summary": "socket timeout uncertainty"},
            }]

    graph = AssociativeConceptGraph(tmp_path / "synced.json")
    report = graph.sync_from_runtime(
        Memory(),
        knowledge_store={"claims": [{
            "claim_id": "claim-9",
            "statement": "socket reconnect behavior is transport dependent",
            "status": "UNVERIFIED_RESEARCH_OBSERVATION",
        }]},
        uncertainty_ledger=Ledger(),
    )
    assert report["success"] is True
    assert report["items_synced"] == 4
    assert any(row["item_id"] == "failure-7" for row in graph.recall("socket"))
    assert any(row["item_id"] == "claim-9" for row in graph.recall("transport"))
    claim = next(row for row in graph.recall("transport") if row["item_id"] == "claim-9")
    assert claim["trust_status"] == "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
    assert any(row["item_id"] == "belief-1" for row in graph.recall("uncertainty"))


def test_structural_edges_persist_with_relation_labels(tmp_path):
    path = tmp_path / "structural.json"
    graph = AssociativeConceptGraph(path)
    graph.ingest_item("claim", "transport timeout observation", ["transport"])
    graph.link_concepts("transport", "socket", relation="depends_on", weight=1.5)
    restored = AssociativeConceptGraph(path)
    assert restored.edge_relations["transport"]["socket"] == "depends_on"
    assert restored.recall("socket", max_hops=1)
