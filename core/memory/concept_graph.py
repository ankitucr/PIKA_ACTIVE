"""Deterministic associative memory with bounded spreading activation.

All observations retain their original trust labels. This module is a retrieval
index, not a trust-admission mechanism.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable


_TOKEN = re.compile(r"[A-Za-z0-9_]+")
_STOP = {"the", "and", "for", "with", "from", "that", "this", "into", "are", "was", "were", "you", "your"}


def _tokens(value: str) -> list[str]:
    return [w.lower() for w in _TOKEN.findall(value) if len(w) > 1 and w.lower() not in _STOP]


def _concept(value: str) -> str:
    return " ".join(_tokens(str(value)))[:160]


class AssociativeConceptGraph:
    """Persistent concept/item graph with BM25 plus bounded activation."""

    SCHEMA = "pika.associative_concept_graph.v1"

    def __init__(self, path: str | Path | None = None, *, version_registry: Any = None,
                 decay: float = 0.55) -> None:
        self.path = Path(path) if path is not None else Path("data/associative_concept_graph.json")
        self.version_registry = version_registry
        self.decay = min(0.95, max(0.05, float(decay)))
        self._lock = threading.RLock()
        self.items: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, float]] = defaultdict(dict)
        self.edge_relations: dict[str, dict[str, str]] = defaultdict(dict)
        self._load()

    def _load(self) -> None:
        if self.path.is_symlink() or not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(data, dict) or data.get("schema") != self.SCHEMA:
            return
        items = data.get("items", {})
        edges = data.get("edges", {})
        relations = data.get("edge_relations", {})
        if isinstance(items, dict):
            self.items = {str(k): v for k, v in items.items() if isinstance(v, dict)}
        if isinstance(relations, dict):
            for source, targets in relations.items():
                if isinstance(source, str) and isinstance(targets, dict):
                    self.edge_relations[source] = {
                        str(target): str(relation)[:80]
                        for target, relation in targets.items()
                        if isinstance(relation, str)
                    }
        if isinstance(edges, dict):
            for source, targets in edges.items():
                if isinstance(source, str) and isinstance(targets, dict):
                    self.edges[source] = {
                        str(target): float(weight) for target, weight in targets.items()
                        if isinstance(weight, (int, float)) and math.isfinite(float(weight)) and float(weight) > 0
                    }

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("concept graph symlink rejected")
        payload = {"schema": self.SCHEMA, "items": self.items,
                   "edges": {k: dict(v) for k, v in sorted(self.edges.items())},
                   "edge_relations": {k: dict(v) for k, v in sorted(self.edge_relations.items())}}
        fd, name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            try:
                if os.path.exists(name):
                    os.unlink(name)
            except OSError:
                pass

    def ingest_item(self, item_id: str, text: str, concepts: list[str] | None = None,
                    source_path: str | None = None, memory_id: str | None = None,
                    trust_status: str = "OBSERVED") -> dict[str, Any]:
        if not isinstance(item_id, str) or not item_id.strip() or len(item_id) > 512:
            raise ValueError("item_id must be non-empty text")
        if not isinstance(text, str):
            raise TypeError("text must be text")
        found = [_concept(x) for x in (concepts or []) if isinstance(x, str)]
        found.extend(_tokens(text))
        normalized = list(dict.fromkeys(x for x in found if x))[:100]
        row = {"item_id": item_id.strip(), "text": text[:20000],
               "tokens": _tokens(text)[:4000], "concepts": normalized,
               "source_path": str(source_path).replace("\\", "/") if source_path else None,
               "memory_id": memory_id, "trust_status": str(trust_status)[:100]}
        with self._lock:
            self.items[row["item_id"]] = row
            for i, left in enumerate(normalized):
                self.edges.setdefault(left, {})
                for right in normalized[i + 1:]:
                    if left != right:
                        self.edges[left][right] = min(10.0, self.edges[left].get(right, 0.0) + 1.0)
                        self.edges[right][left] = min(10.0, self.edges[right].get(left, 0.0) + 1.0)
            self._persist()
        return dict(row)

    def link_concepts(self, source_concept: str, target_concept: str,
                      relation: str = "co_occurs", weight: float = 1.0) -> dict[str, Any]:
        source, target = _concept(source_concept), _concept(target_concept)
        if not source or not target or source == target:
            raise ValueError("two distinct concepts are required")
        if not isinstance(relation, str) or not relation.strip() or len(relation) > 80:
            raise ValueError("relation must be non-empty text of at most 80 characters")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(float(weight)) or not 0 < float(weight) <= 10:
            raise ValueError("weight must be finite and in (0, 10]")
        relation = relation.strip()
        with self._lock:
            self.edges.setdefault(source, {})[target] = min(
                10.0, self.edges[source].get(target, 0.0) + float(weight)
            )
            self.edges.setdefault(target, {})[source] = min(
                10.0, self.edges[target].get(source, 0.0) + float(weight)
            )
            self.edge_relations.setdefault(source, {})[target] = relation
            self.edge_relations.setdefault(target, {})[source] = relation
            self._persist()
        return {"source": source, "target": target, "relation": relation,
                "weight": float(weight)}

    def _stale(self, row: dict[str, Any]) -> bool:
        mid = row.get("memory_id")
        if not isinstance(mid, str) or self.version_registry is None:
            return row.get("staleness") == "STALE"
        state = self.version_registry.current_records().get(mid)
        return isinstance(state, dict) and state.get("status") == "STALE"

    @staticmethod
    def _bm25(query_terms: list[str], docs: list[dict[str, Any]]) -> list[float]:
        if not docs or not query_terms:
            return [0.0] * len(docs)
        n = len(docs)
        lengths = [len(d.get("tokens", [])) for d in docs]
        avg = sum(lengths) / max(1, n)
        df = {term: sum(term in set(d.get("tokens", [])) for d in docs) for term in set(query_terms)}
        scores = []
        for doc, length in zip(docs, lengths):
            tf = defaultdict(int)
            for term in doc.get("tokens", []):
                tf[term] += 1
            score = 0.0
            for term in query_terms:
                freq = tf[term]
                if not freq:
                    continue
                idf = math.log(1.0 + (n - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * (freq * 2.2) / (freq + 1.2 * (0.25 + 0.75 * length / max(avg, 1)))
            scores.append(score)
        return scores

    def recall(self, query: str, top_k: int = 8, max_hops: int = 2,
               include_stale: bool = False) -> list[dict[str, Any]]:
        if not isinstance(query, str):
            raise TypeError("query must be text")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 0:
            raise ValueError("top_k must be a non-negative integer")
        if isinstance(max_hops, bool) or not isinstance(max_hops, int) or not 0 <= max_hops <= 8:
            raise ValueError("max_hops must be between 0 and 8")
        with self._lock:
            rows = [dict(v) for v in self.items.values()
                    if include_stale or not self._stale(v)]
            if not rows or top_k == 0:
                return []
            terms = _tokens(query)
            lexical = self._bm25(terms, rows)
            activation: dict[str, float] = defaultdict(float)
            distance: dict[str, int] = {}
            frontier = {t: 1.0 for t in terms}
            visited: set[str] = set()
            for hop in range(max_hops + 1):
                next_frontier: dict[str, float] = defaultdict(float)
                for node, value in frontier.items():
                    if node in visited:
                        continue
                    visited.add(node)
                    activation[node] = max(activation[node], value)
                    distance[node] = min(distance.get(node, hop), hop)
                    for neighbour, weight in self.edges.get(node, {}).items():
                        if neighbour not in visited:
                            next_frontier[neighbour] = max(next_frontier[neighbour],
                                value * self.decay * min(1.0, weight / 2.0))
                frontier = next_frontier
            max_lex = max(lexical, default=0.0) or 1.0
            results = []
            for row, lex in zip(rows, lexical):
                concept_score = max((activation.get(c, 0.0) for c in row.get("concepts", [])), default=0.0)
                score = lex / max_lex + concept_score
                if score <= 0:
                    continue
                row.update({"score": round(score, 8), "lexical_score": round(lex, 8),
                            "activation_score": round(concept_score, 8),
                            "hop_distance": min((distance[c] for c in row.get("concepts", []) if c in distance), default=None),
                            "staleness": "STALE" if self._stale(row) else "ACTIVE",
                            "trust_status": row.get("trust_status", "OBSERVED")})
                results.append(row)
            results.sort(key=lambda x: (-x["score"], x["item_id"]))
            return results[:top_k]

    def sync_from_runtime(self, memory_manager: Any, knowledge_store: Any = None,
                          uncertainty_ledger: Any = None) -> dict[str, Any]:
        count = 0
        warnings: list[str] = []

        # Read every existing memory bucket, including failures and episodes.
        # retrieve_history intentionally retains stale entries for graph audit;
        # recall applies MemoryVersionRegistry filtering at query time.
        memory_buckets: dict[str, Any] = {}
        if memory_manager is not None:
            history_reader = getattr(memory_manager, "retrieve_history", None)
            if callable(history_reader):
                try:
                    history = history_reader()
                    if isinstance(history, dict):
                        memory_buckets = history
                except (OSError, ValueError, TypeError) as exc:
                    warnings.append(f"memory_history_unavailable:{type(exc).__name__}")
            if not memory_buckets:
                memory_buckets = {
                    name: getattr(memory_manager, name, [])
                    for name in ("episodes", "skills", "failures", "knowledge", "lessons")
                }

        for bucket, values in sorted(memory_buckets.items()):
            if not isinstance(values, (list, tuple)):
                continue
            for index, item in enumerate(values):
                if not isinstance(item, dict):
                    continue
                identifier = str(
                    item.get("id") or item.get("memory_id") or f"{bucket}:{index}"
                )
                body = json.dumps(item, ensure_ascii=False, default=str)
                concepts = [
                    str(value) for value in item.get("concepts", [])
                    if isinstance(value, str)
                ] if isinstance(item.get("concepts"), list) else []
                concepts.append(str(bucket))
                self.ingest_item(
                    identifier, body, concepts,
                    source_path=item.get("source_path") or item.get("path"),
                    memory_id=item.get("memory_id"),
                    trust_status=str(
                        item.get("trust_status") or item.get("trust") or "OBSERVED"
                    ),
                )
                count += 1

        # Accept either an object with facts/claims or a mapping. Research
        # claims are observations only and never enter trusted-learning admission.
        knowledge_rows: list[Any] = []
        if isinstance(knowledge_store, dict):
            for key in ("facts", "claims"):
                values = knowledge_store.get(key, [])
                if isinstance(values, list):
                    knowledge_rows.extend(values)
        elif knowledge_store is not None:
            for key in ("facts", "claims"):
                values = getattr(knowledge_store, key, [])
                if isinstance(values, list):
                    knowledge_rows.extend(values)

        for index, item in enumerate(knowledge_rows):
            if not isinstance(item, dict):
                continue
            identifier = str(item.get("id") or item.get("claim_id") or f"knowledge:{index}")
            concepts = item.get("concepts", [])
            concepts = [str(value) for value in concepts if isinstance(value, str)] if isinstance(concepts, list) else []
            concepts.append("research_claim")
            self.ingest_item(
                identifier, json.dumps(item, ensure_ascii=False, default=str),
                concepts,
                source_path=item.get("source_path") or item.get("path"),
                memory_id=item.get("memory_id"),
                trust_status=str(
                    item.get("trust_status") or item.get("trust")
                    or "OBSERVED_NOT_YET_VERIFIED_FOR_REUSE"
                ),
            )
            count += 1

        # Use the ledger's existing verified, read-only row reader. It retains
        # the ledger's portable lock and hash-chain validation; this code adds
        # no new lock and never writes to the ledger.
        if uncertainty_ledger is not None:
            reader = getattr(uncertainty_ledger, "_rows", None)
            try:
                ledger_rows = reader() if callable(reader) else []
            except (OSError, ValueError, TypeError) as exc:
                ledger_rows = []
                warnings.append(f"uncertainty_ledger_unavailable:{type(exc).__name__}")
            for index, event in enumerate(ledger_rows):
                if not isinstance(event, dict):
                    continue
                payload = event.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                concepts = ["uncertainty", str(event.get("event_type") or "observation")]
                concepts.extend(
                    str(value) for value in payload.get("concepts", [])
                    if isinstance(value, str)
                ) if isinstance(payload.get("concepts"), list) else None
                identifier = str(
                    payload.get("id") or payload.get("belief_id")
                    or f"uncertainty:{event.get('sequence', index)}"
                )
                self.ingest_item(
                    identifier, json.dumps(event, ensure_ascii=False, default=str),
                    concepts, memory_id=payload.get("memory_id"),
                    trust_status=str(
                        payload.get("trust_status") or payload.get("trust") or "OBSERVED"
                    ),
                )
                count += 1

        return {"success": True, "items_synced": count,
                "node_count": len(self.edges),
                "edge_count": sum(len(v) for v in self.edges.values()) // 2,
                "warnings": warnings}
        return {"success": True, "items_synced": count,
                "node_count": len(self.edges), "edge_count": sum(len(v) for v in self.edges.values()) // 2}
