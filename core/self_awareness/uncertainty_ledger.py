from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any

from core.portable_lock import lock_fd as acquire_lock_fd, unlock_fd as release_lock_fd


class UncertaintyLedgerError(ValueError):
    """Raised when the uncertainty journal cannot be safely read or extended."""


class UncertaintyLedger:
    """Append-only, hash-chained uncertainty journal.

    Corrections never rewrite an earlier belief. A resolution is a new event
    that points to the original record and carries its evidence/provenance.
    """

    MAX_BYTES = 32 * 1024 * 1024

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().absolute()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._thread_lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.parent.is_symlink():
            raise UncertaintyLedgerError("Uncertainty journal parent may not be a symlink.")

    @staticmethod
    def _canonical(value: dict[str, Any]) -> bytes:
        return json.dumps(
            value, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")

    @staticmethod
    def _digest(value: Any) -> str:
        raw = json.dumps(
            value, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _open_lock(self) -> int:
        if self.lock_path.is_symlink():
            raise UncertaintyLedgerError("Uncertainty lock symlink rejected.")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.lock_path, flags, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise UncertaintyLedgerError("Uncertainty lock must be a regular file.")
        return fd

    def _read_rows_unlocked(self) -> list[dict[str, Any]]:
        if self.path.is_symlink():
            raise UncertaintyLedgerError("Uncertainty journal symlink rejected.")
        if not self.path.exists():
            return []
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.path, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise UncertaintyLedgerError("Uncertainty journal must be a regular file.")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.MAX_BYTES:
                    raise UncertaintyLedgerError("Uncertainty journal exceeds size limit.")
                chunks.append(chunk)
        finally:
            os.close(fd)
        try:
            lines = b"".join(chunks).decode("utf-8").splitlines()
        except UnicodeError as exc:
            raise UncertaintyLedgerError("Uncertainty journal is not UTF-8.") from exc

        rows: list[dict[str, Any]] = []
        previous = "GENESIS"
        for number, line in enumerate(lines, 1):
            if not line:
                raise UncertaintyLedgerError(f"Empty journal line: {number}")
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise UncertaintyLedgerError(f"Malformed journal line: {number}") from exc
            if not isinstance(row, dict) or row.get("prev_hash") != previous:
                raise UncertaintyLedgerError(f"Hash chain mismatch at line {number}.")
            stored = row.get("entry_hash")
            body = {key: value for key, value in row.items() if key != "entry_hash"}
            expected = hashlib.sha256(self._canonical(body)).hexdigest()
            if not isinstance(stored, str) or stored != expected:
                raise UncertaintyLedgerError(f"Entry hash mismatch at line {number}.")
            previous = stored
            rows.append(row)
        return rows

    def _rows(self) -> list[dict[str, Any]]:
        with self._thread_lock:
            lock_fd = self._open_lock()
            try:
                acquire_lock_fd(lock_fd, exclusive=False)
                return self._read_rows_unlocked()
            finally:
                try:
                    release_lock_fd(lock_fd)
                finally:
                    os.close(lock_fd)

    def _append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")
        with self._thread_lock:
            lock_fd = self._open_lock()
            try:
                acquire_lock_fd(lock_fd, exclusive=True)
                rows = self._read_rows_unlocked()
                previous = rows[-1]["entry_hash"] if rows else "GENESIS"
                body = {
                    "sequence": len(rows) + 1,
                    "timestamp": time.time(),
                    "event_type": event_type,
                    "payload": payload,
                    "prev_hash": previous,
                }
                row = dict(body, entry_hash=hashlib.sha256(self._canonical(body)).hexdigest())
                encoded = self._canonical(row) + b"\n"
                flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(self.path, flags, 0o600)
                try:
                    metadata = os.fstat(fd)
                    if not stat.S_ISREG(metadata.st_mode):
                        raise UncertaintyLedgerError("Uncertainty journal must be a regular file.")
                    if metadata.st_size + len(encoded) > self.MAX_BYTES:
                        raise UncertaintyLedgerError("Uncertainty journal exceeds size limit.")
                    if os.name == "posix":
                        os.fchmod(fd, 0o600)
                    offset = 0
                    while offset < len(encoded):
                        written = os.write(fd, encoded[offset:])
                        if written <= 0:
                            raise OSError("Short uncertainty journal append.")
                        offset += written
                    os.fsync(fd)
                finally:
                    os.close(fd)
                return row
            finally:
                try:
                    release_lock_fd(lock_fd)
                finally:
                    os.close(lock_fd)

    def record_belief(self, belief: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(belief, dict) or not belief:
            raise ValueError("belief must be a non-empty dictionary")
        normalized = json.loads(self._canonical(belief).decode("utf-8"))
        source_hash = normalized.get("source_sha256")
        if source_hash is not None and (
            not isinstance(source_hash, str) or len(source_hash) != 64
            or any(char not in "0123456789abcdef" for char in source_hash)
        ):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        belief_id = str(normalized.get("belief_id") or self._digest(normalized)[:24])
        normalized["belief_id"] = belief_id
        normalized.setdefault("status", "UNVERIFIED_BELIEF")
        normalized.setdefault("provenance", {"source": "native_reasoning"})
        row = self._append("belief", normalized)
        return {"belief_id": belief_id, "sequence": row["sequence"], "entry_hash": row["entry_hash"]}

    def record_unknown(self, concept: str, context: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(concept, str) or not concept.strip():
            raise ValueError("concept must be a non-empty string")
        if not isinstance(context, dict):
            raise TypeError("context must be a dictionary")
        payload = {"concept": concept.strip()[:512], "context": context}
        unknown_id = self._digest(payload)[:24]
        payload["unknown_id"] = unknown_id
        row = self._append("unknown", payload)
        return {"unknown_id": unknown_id, "sequence": row["sequence"], "entry_hash": row["entry_hash"]}

    def record_contradiction(
        self, left: str, right: str, evidence: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not isinstance(left, str) or not left.strip():
            raise ValueError("left contradiction side must be non-empty text")
        if not isinstance(right, str) or not right.strip():
            raise ValueError("right contradiction side must be non-empty text")
        if evidence is not None and not isinstance(evidence, dict):
            raise TypeError("evidence must be a dictionary or None")
        payload = {
            "left": left.strip()[:2048],
            "right": right.strip()[:2048],
            "evidence": evidence or {},
            "status": "UNRESOLVED_CONTRADICTION",
        }
        contradiction_id = self._digest(payload)[:24]
        payload["contradiction_id"] = contradiction_id
        row = self._append("contradiction", payload)
        return {
            "contradiction_id": contradiction_id,
            "sequence": row["sequence"],
            "entry_hash": row["entry_hash"],
            "status": payload["status"],
        }

    def resolve(self, belief_id: str, evidence: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(belief_id, str) or not belief_id.strip():
            raise ValueError("belief_id must be non-empty text")
        if not isinstance(evidence, dict) or not evidence:
            raise ValueError("resolution evidence must be a non-empty dictionary")
        rows = self._rows()
        known_ids = set()
        for row in rows:
            payload = row.get("payload", {})
            if row.get("event_type") == "belief":
                known_ids.add(payload.get("belief_id"))
            elif row.get("event_type") == "unknown":
                known_ids.add(payload.get("unknown_id"))
            elif row.get("event_type") == "contradiction":
                known_ids.add(payload.get("contradiction_id"))
        if belief_id not in known_ids:
            raise KeyError(f"Unknown belief or uncertainty id: {belief_id}")
        row = self._append("resolution", {
            "belief_id": belief_id,
            "evidence": evidence,
            "provenance": "append_only_resolution_event",
        })
        return {
            "belief_id": belief_id,
            "sequence": row["sequence"],
            "entry_hash": row["entry_hash"],
            "resolved": True,
        }

    def mark_stale(self, source_sha256: str) -> int:
        if not isinstance(source_sha256, str) or len(source_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in source_sha256
        ):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        rows = self._rows()
        resolved = {
            row.get("payload", {}).get("belief_id")
            for row in rows if row.get("event_type") in {"resolution", "stale"}
        }
        matching = []
        for row in rows:
            payload = row.get("payload", {})
            if row.get("event_type") == "belief" and payload.get("source_sha256") == source_sha256:
                belief_id = payload.get("belief_id")
                if belief_id not in resolved and belief_id not in matching:
                    matching.append(belief_id)
        for belief_id in matching:
            self._append("stale", {
                "belief_id": belief_id,
                "source_sha256": source_sha256,
                "reason": "source_hash_changed_or_invalidated",
            })
        return len(matching)

    def snapshot(self) -> dict[str, Any]:
        rows = self._rows()
        resolutions = {
            row.get("payload", {}).get("belief_id"): row
            for row in rows if row.get("event_type") == "resolution"
        }
        stale = {
            row.get("payload", {}).get("belief_id")
            for row in rows if row.get("event_type") == "stale"
        }
        beliefs = [row["payload"] for row in rows if row.get("event_type") == "belief"]
        unknowns = [
            row["payload"] for row in rows
            if row.get("event_type") == "unknown"
            and row["payload"].get("unknown_id") not in resolutions
        ]
        contradictions = [
            row["payload"] for row in rows
            if row.get("event_type") == "contradiction"
            and row["payload"].get("contradiction_id") not in resolutions
        ]
        active_beliefs = [
            item for item in beliefs
            if item.get("belief_id") not in stale
            and item.get("belief_id") not in resolutions
        ]
        return {
            "schema": "pika.uncertainty_snapshot.v1",
            "journal_valid": True,
            "entries": len(rows),
            "beliefs": active_beliefs,
            "unresolved_unknowns": unknowns,
            "unresolved_contradictions": contradictions,
            "stale_belief_count": len(stale),
            "resolved_count": len(resolutions),
        }

    def verify_journal(self) -> dict[str, Any]:
        try:
            rows = self._rows()
            return {
                "valid": True,
                "entries": len(rows),
                "head_hash": rows[-1]["entry_hash"] if rows else "GENESIS",
            }
        except (OSError, ValueError, UnicodeError) as exc:
            return {
                "valid": False,
                "entries": 0,
                "error": f"{type(exc).__name__}:{str(exc)[:160]}",
            }
