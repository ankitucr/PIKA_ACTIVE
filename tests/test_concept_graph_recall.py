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
