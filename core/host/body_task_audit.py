"""Durable tamper-evident audit journal for Brain-to-PC-body dispatches.

The journal is append-only. Each canonical JSONL record is linked to the
previous record with SHA-256. A separate lock file is used because Windows
byte-range locking may initialize byte zero in an empty lock file.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

from core.portable_lock import lock_fd, unlock_fd

ZERO_HASH = "0" * 64
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
MAX_RECORD_BYTES = 1024 * 1024


class BodyTaskAuditError(RuntimeError):
    """Raised when the durable audit journal cannot be trusted or written."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _reject_symlink_components(path: Path) -> None:
    absolute = Path(os.path.abspath(path.expanduser()))
    current = absolute
    while True:
        if current.is_symlink() or (
            callable(getattr(os.path, "isjunction", None))
            and os.path.isjunction(current)
        ):
            raise BodyTaskAuditError("Symlink or junction in audit journal path.")
        if current.parent == current:
            break
        current = current.parent


class BodyTaskAuditJournal:
    """Process-safe append-only JSONL journal with a SHA-256 hash chain."""

    def __init__(self, path: str | Path, *, max_bytes: int = MAX_JOURNAL_BYTES) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1024:
            raise ValueError("max_bytes must be an integer of at least 1024.")
        self.path = Path(os.path.abspath(Path(path).expanduser()))
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.max_bytes = max_bytes
        _reject_symlink_components(self.path)
        parent_existed = self.path.parent.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not parent_existed:
            if os.name == "posix":
                self.path.parent.chmod(0o700)
            elif os.name == "nt":
                from core.windows_acl import set_owner_only_acl
                if not set_owner_only_acl(self.path.parent):
                    raise BodyTaskAuditError("Could not establish an owner-only audit directory ACL.")
        _reject_symlink_components(self.path)
        self._verify_directory_acl()

    def _verify_directory_acl(self) -> None:
        if not self.path.parent.is_dir() or self.path.parent.is_symlink():
            raise BodyTaskAuditError("Audit journal parent must be a regular directory.")
        if os.name == "posix":
            metadata = self.path.parent.stat()
            if stat.S_IMODE(metadata.st_mode) & 0o077:
                raise BodyTaskAuditError("Audit journal directory must be owner-only (0700).")
            get_uid = getattr(os, "geteuid", None)
            if callable(get_uid) and metadata.st_uid != get_uid():
                raise BodyTaskAuditError("Audit journal directory must be owned by the current user.")
        elif os.name == "nt":
            from core.windows_acl import is_owner_only_acl
            if not is_owner_only_acl(self.path.parent):
                raise BodyTaskAuditError("Audit journal directory ACL is not restricted.")
        else:
            raise BodyTaskAuditError("Unsupported platform for audit journal ACL verification.")

    @staticmethod
    def _verify_file_acl(path: Path, metadata: os.stat_result, *, created: bool) -> None:
        if not stat.S_ISREG(metadata.st_mode):
            raise BodyTaskAuditError("Audit journal files must be regular files.")
        if os.name == "posix":
            if stat.S_IMODE(metadata.st_mode) & 0o077:
                raise BodyTaskAuditError("Audit journal files must be owner-only (0600).")
            get_uid = getattr(os, "geteuid", None)
            if callable(get_uid) and metadata.st_uid != get_uid():
                raise BodyTaskAuditError("Audit journal files must be owned by the current user.")
        elif os.name == "nt":
            from core.windows_acl import is_owner_only_acl, set_owner_only_acl
            accepted = set_owner_only_acl(path) if created else is_owner_only_acl(path)
            if not accepted or not is_owner_only_acl(path):
                raise BodyTaskAuditError("Audit journal file ACL is not restricted.")
        else:
            raise BodyTaskAuditError("Unsupported platform for audit journal ACL verification.")

    def _open_file(self, path: Path, flags: int) -> int:
        _reject_symlink_components(path)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        created = False
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
            created = True
        except FileExistsError:
            fd = os.open(path, flags | nofollow)
        try:
            if path.is_symlink():
                raise BodyTaskAuditError("Audit journal symlink rejected.")
            metadata = os.fstat(fd)
            self._verify_file_acl(path, metadata, created=created)
            return fd
        except Exception:
            os.close(fd)
            raise

    def _locked(self):
        class _Lock:
            def __init__(inner, journal: "BodyTaskAuditJournal") -> None:
                inner.journal = journal
                inner.fd = -1

            def __enter__(inner):
                inner.fd = inner.journal._open_file(inner.journal.lock_path, os.O_RDWR)
                try:
                    lock_fd(inner.fd, exclusive=True)
                except Exception:
                    os.close(inner.fd)
                    inner.fd = -1
                    raise
                return inner

            def __exit__(inner, exc_type, exc, tb):
                try:
                    unlock_fd(inner.fd)
                finally:
                    os.close(inner.fd)
        return _Lock(self)

    def _read_rows_unlocked(self) -> tuple[list[dict[str, Any]], int]:
        if self.path.is_symlink():
            raise BodyTaskAuditError("Audit journal symlink rejected.")
        if not self.path.exists():
            return [], 0
        fd = self._open_file(self.path, os.O_RDONLY)
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_bytes:
                    raise BodyTaskAuditError("Audit journal exceeds its size limit.")
                chunks.append(chunk)
        finally:
            os.close(fd)
        raw = b"".join(chunks)
        if raw and not raw.endswith(b"\n"):
            raise BodyTaskAuditError("Audit journal ends with a partial JSONL record.")
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeError as exc:
            raise BodyTaskAuditError("Audit journal is not valid UTF-8.") from exc

        rows: list[dict[str, Any]] = []
        previous = ZERO_HASH
        for number, line in enumerate(lines, 1):
            if not line:
                raise BodyTaskAuditError(f"Empty audit journal line at {number}.")
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise BodyTaskAuditError(f"Invalid JSON at audit journal line {number}.") from exc
            if not isinstance(row, dict) or not isinstance(row.get("prev_hash"), str):
                raise BodyTaskAuditError(f"Invalid audit journal record at line {number}.")
            supplied = row.get("entry_hash")
            body = {key: value for key, value in row.items() if key != "entry_hash"}
            expected = hashlib.sha256(_canonical(body)).hexdigest()
            if row.get("prev_hash") != previous or supplied != expected:
                raise BodyTaskAuditError(f"Audit hash chain mismatch at line {number}.")
            previous = expected
            rows.append(row)
        return rows, total

    def append_record(self, record: dict[str, Any]) -> dict[str, Any]:
        """Append one JSON object and return the persisted hash-linked row."""
        if not isinstance(record, dict):
            raise TypeError("Audit record must be a dictionary.")
        if "prev_hash" in record or "entry_hash" in record:
            raise ValueError("Audit records cannot supply reserved hash-chain fields.")
        try:
            material = _canonical(record)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Audit record must contain finite JSON-compatible values.") from exc
        if len(material) > MAX_RECORD_BYTES:
            raise ValueError("Audit record exceeds the per-record size limit.")

        with self._locked():
            rows, size = self._read_rows_unlocked()
            previous = rows[-1]["entry_hash"] if rows else ZERO_HASH
            body = dict(record)
            body["prev_hash"] = previous
            entry_hash = hashlib.sha256(_canonical(body)).hexdigest()
            row = {**body, "entry_hash": entry_hash}
            encoded = _canonical(row) + b"\n"
            if size + len(encoded) > self.max_bytes:
                raise BodyTaskAuditError("Audit journal size limit reached.")
            fd = self._open_file(self.path, os.O_WRONLY | os.O_APPEND)
            try:
                offset = 0
                while offset < len(encoded):
                    written = os.write(fd, encoded[offset:])
                    if written <= 0:
                        raise OSError("Short audit journal append.")
                    offset += written
                os.fsync(fd)
            finally:
                os.close(fd)
            return row

    def verify_journal(self) -> dict[str, Any]:
        """Verify the complete journal and return a machine-readable report."""
        try:
            with self._locked():
                rows, size = self._read_rows_unlocked()
            return {
                "valid": True,
                "entries": len(rows),
                "last_hash": rows[-1]["entry_hash"] if rows else ZERO_HASH,
                "size_bytes": size,
                "errors": [],
            }
        except (OSError, ValueError, BodyTaskAuditError, TypeError) as exc:
            return {
                "valid": False,
                "entries": None,
                "last_hash": None,
                "size_bytes": self.path.stat().st_size if self.path.exists() and not self.path.is_symlink() else 0,
                "errors": [f"{type(exc).__name__}: {str(exc)[:300]}"],
            }
