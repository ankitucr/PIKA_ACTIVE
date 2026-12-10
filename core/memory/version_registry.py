from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from memory.manager import MemoryManager


class MemoryVersionError(ValueError):
    """Invalid version pin or source evidence."""


class MemoryVersionRegistry:
    """Append-only source-version history backed by the existing MemoryManager.

    Every state transition is an immutable knowledge record. A stale version is
    retained for audit and is never silently made current by a filesystem scan.
    """

    SCHEMA = "pika.memory_version_event.v1"

    def __init__(
        self,
        memory_manager: MemoryManager | None = None,
        *,
        root: str | Path | None = None,
        uncertainty_ledger: Any = None,
    ) -> None:
        self.root = Path(root or Path(__file__).resolve().parents[2]).expanduser().resolve()
        self.memory_manager = memory_manager or MemoryManager(self.root / "data" / "memory.json")
        self.uncertainty_ledger = uncertainty_ledger
        self.memory_manager.version_registry = self

    @staticmethod
    def _path(value: Any) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise MemoryVersionError("source path must be non-empty relative text")
        raw = value.strip()
        win = PureWindowsPath(raw)
        if win.is_absolute() or win.drive or raw.startswith(("/", "\\\\")):
            raise MemoryVersionError("absolute source paths are rejected")
        canonical = PurePosixPath(raw.replace("\\", "/")).as_posix()
        path = PurePosixPath(canonical)
        if (
            path.is_absolute()
            or canonical in {"", "."}
            or any(part in {"", ".", ".."} for part in path.parts)
            or re.match(r"^[A-Za-z]:", canonical)
        ):
            raise MemoryVersionError("source path must be a canonical POSIX relative path")
        return path.as_posix()

    @staticmethod
    def _digest(value: Any) -> str:
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
            raise MemoryVersionError("source SHA-256 must be 64 hexadecimal characters")
        return value.lower()

    def _source_record(self, source: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(source, dict):
            raise TypeError("source must be a dictionary")
        path = self._path(source.get("path") or source.get("source_path") or source.get("file"))
        digest = source.get("source_sha256") or source.get("sha256")
        if digest is None:
            content = source.get("content")
            if isinstance(content, str):
                raw = content.encode("utf-8")
            elif isinstance(content, bytes):
                raw = content
            else:
                target = self.root.joinpath(*PurePosixPath(path).parts)
                cursor = self.root
                for part in PurePosixPath(path).parts:
                    cursor = cursor / part
                    if cursor.is_symlink():
                        raise MemoryVersionError("symlinked source path rejected")
                if not target.is_file():
                    raise MemoryVersionError("source file does not exist and no content/hash was supplied")
                raw = target.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
        digest = self._digest(digest)
        return {
            "path": path,
            "sha256": digest,
            "commit": str(source.get("commit") or source.get("commit_sha") or "")[:128] or None,
            "symbol": str(source.get("symbol") or "")[:256] or None,
            "trust_status": str(source.get("trust_status") or source.get("trust") or "UNVERIFIED")[:80],
            "evidence_status": str(source.get("evidence_status") or "UNVERIFIED_SOURCE")[:100],
        }

    def _events(self) -> list[dict[str, Any]]:
        rows = getattr(self.memory_manager, "knowledge", [])
        return [
            row for row in rows
            if isinstance(row, dict) and row.get("schema") == self.SCHEMA
        ]

    def _append(self, event: dict[str, Any]) -> None:
        self.memory_manager.remember_knowledge({
            "schema": self.SCHEMA,
            **event,
        })

    def current_records(self) -> dict[str, dict[str, Any]]:
        current: dict[str, dict[str, Any]] = {}
        for event in self._events():
            memory_id = event.get("memory_id")
            if not isinstance(memory_id, str):
                continue
            kind = event.get("event")
            if kind in {"PINNED", "REVALIDATED"}:
                # A new PINNED event must never revive a stale identity. Only
                # the explicit REVALIDATED transition may do that.
                if (
                    kind == "PINNED"
                    and memory_id in current
                    and current[memory_id].get("status") == "STALE"
                ):
                    continue
                current[memory_id] = {
                    "memory_id": memory_id,
                    "source": dict(event.get("source") or {}),
                    "status": "ACTIVE",
                    "event": kind,
                    "recorded_at": event.get("recorded_at"),
                }
            elif kind == "STALE" and memory_id in current:
                current[memory_id] = {
                    **current[memory_id],
                    "status": "STALE",
                    "stale_reason": event.get("reason"),
                    "stale_at": event.get("recorded_at"),
                }
        return current

    def history(self, memory_id: str | None = None) -> list[dict[str, Any]]:
        rows = self._events()
        if memory_id is None:
            return [dict(row) for row in rows]
        return [dict(row) for row in rows if row.get("memory_id") == memory_id]

    def pin_source(self, memory_id: str, source: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(memory_id, str) or not memory_id.strip() or len(memory_id) > 256:
            raise ValueError("memory_id must be non-empty text of at most 256 characters")
        key = memory_id.strip()
        normalized = self._source_record(source)
        existing = self.current_records().get(key)
        if existing is not None:
            if existing.get("status") == "STALE":
                raise MemoryVersionError(
                    "stale memory must pass through explicit revalidate() before reuse"
                )
            if existing.get("source") == normalized:
                return {
                    "memory_id": key,
                    "status": "ACTIVE",
                    "source": normalized,
                    "already_pinned": True,
                }
            raise MemoryVersionError(
                "memory_id already has an active source pin; use revalidate() for a new version"
            )
        self._append({
            "event": "PINNED",
            "memory_id": key,
            "source": normalized,
            "status": "ACTIVE",
        })
        return {"memory_id": key, "status": "ACTIVE", "source": normalized, "already_pinned": False}

    @staticmethod
    def _changed_map(changed_files: dict[str, str]) -> dict[str, str]:
        if not isinstance(changed_files, dict):
            raise TypeError("changed_files must map paths to SHA-256 digests")
        normalized = {}
        for path, digest in changed_files.items():
            normalized[MemoryVersionRegistry._path(path)] = MemoryVersionRegistry._digest(digest)
        return normalized

    def detect_stale(self, changed_files: dict[str, str]) -> list[str]:
        changed = self._changed_map(changed_files)
        stale = []
        for memory_id, current in self.current_records().items():
            if current.get("status") != "ACTIVE":
                continue
            source = current.get("source", {})
            path = source.get("path")
            actual = changed.get(path)
            if actual is not None and actual != source.get("sha256"):
                stale.append(memory_id)
        return sorted(set(stale))

    def mark_stale(
        self,
        memory_ids: list[str],
        reason: str = "source_hash_changed",
    ) -> int:
        if not isinstance(memory_ids, list):
            raise TypeError("memory_ids must be a list")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty text")
        current = self.current_records()
        marked = 0
        for memory_id in dict.fromkeys(memory_ids):
            record = current.get(memory_id)
            if record is None or record.get("status") == "STALE":
                continue
            source_sha = record.get("source", {}).get("sha256")
            if self.uncertainty_ledger is not None and isinstance(source_sha, str):
                self.uncertainty_ledger.mark_stale(source_sha)
            self._append({
                "event": "STALE",
                "memory_id": memory_id,
                "source": dict(record.get("source") or {}),
                "reason": reason.strip()[:256],
                "status": "STALE",
            })
            marked += 1
        return marked

    def revalidate(self, memory_id: str, new_source: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id must be non-empty text")
        current = self.current_records().get(memory_id)
        if current is None:
            raise KeyError(memory_id)
        normalized = self._source_record(new_source)
        previous_sha = current.get("source", {}).get("sha256")
        self._append({
            "event": "REVALIDATED",
            "memory_id": memory_id,
            "source": normalized,
            "previous_source_sha256": previous_sha,
            "status": "ACTIVE",
            "evidence_status": normalized.get("evidence_status"),
        })
        return {
            "memory_id": memory_id,
            "status": "ACTIVE",
            "previous_source_sha256": previous_sha,
            "source": normalized,
        }

    def invalidate_sources(
        self,
        changed_files: dict[str, str],
        *,
        reason: str = "source_hash_changed",
    ) -> dict[str, Any]:
        stale_ids = self.detect_stale(changed_files)
        marked = self.mark_stale(stale_ids, reason=reason)
        return {"detected": stale_ids, "marked": marked, "reason": reason}

    def reconcile_project(
        self,
        *,
        reason: str = "source_hash_changed_after_promotion",
        maximum_files: int = 2000,
        maximum_file_bytes: int = 5_000_000,
    ) -> dict[str, Any]:
        """Re-hash pinned project sources after a promotion/rollback boundary."""
        if isinstance(maximum_files, bool) or not isinstance(maximum_files, int) or not 1 <= maximum_files <= 10000:
            raise ValueError("maximum_files must be between 1 and 10000")
        if isinstance(maximum_file_bytes, bool) or not isinstance(maximum_file_bytes, int) or not 1 <= maximum_file_bytes <= 50_000_000:
            raise ValueError("maximum_file_bytes must be between 1 and 50000000")
        changed: dict[str, str] = {}
        missing: list[str] = []
        errors: list[str] = []
        records = self.current_records()
        for memory_id, record in list(sorted(records.items()))[:maximum_files]:
            if record.get("status") != "ACTIVE":
                continue
            relative = record.get("source", {}).get("path")
            try:
                normalized = self._path(relative)
                target = self.root.joinpath(*PurePosixPath(normalized).parts)
                cursor = self.root
                for part in PurePosixPath(normalized).parts:
                    cursor = cursor / part
                    if cursor.is_symlink():
                        raise MemoryVersionError("symlinked source path rejected")
                if not target.is_file():
                    missing.append(memory_id)
                    continue
                if target.stat().st_size > maximum_file_bytes:
                    errors.append(f"{memory_id}:source_size_limit")
                    continue
                changed[normalized] = hashlib.sha256(target.read_bytes()).hexdigest()
            except (OSError, UnicodeError, ValueError, MemoryVersionError) as exc:
                errors.append(f"{memory_id}:{type(exc).__name__}")
        stale_ids = self.detect_stale(changed)
        marked = self.mark_stale(stale_ids, reason=reason)
        missing_marked = self.mark_stale(missing, reason="source_file_missing_after_promotion")
        return {
            "status": "RECONCILED",
            "checked": len(changed) + len(missing) + len(errors),
            "detected": stale_ids,
            "marked": marked,
            "missing": sorted(missing),
            "missing_marked": missing_marked,
            "errors": errors,
            "reason": reason,
        }

    def summary(self) -> dict[str, Any]:
        records = self.current_records()
        return {
            "schema": "pika.memory_version_summary.v1",
            "pinned": len(records),
            "active": sum(item.get("status") == "ACTIVE" for item in records.values()),
            "stale": sum(item.get("status") == "STALE" for item in records.values()),
            "audit_events": len(self._events()),
            "trusted_reuse_policy": "STALE_EXCLUDED_UNTIL_EXPLICIT_REVALIDATION",
        }
