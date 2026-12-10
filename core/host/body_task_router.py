"""Allow-listed Brain-to-PC-body dispatcher.

This is a typed task router, not a shell. Local PC-body results always remain
UNVERIFIED_LOCAL and can never authorize trusted learning or promotion.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from core.host.body_task_audit import BodyTaskAuditJournal


class BodyTaskRouter:
    ALLOWED = frozenset({
        "status", "workspace.list", "workspace.read", "workspace.create",
        "sandbox.tests",
    })
    MAX_TASK_BYTES = 64 * 1024

    def __init__(
        self,
        body: Any,
        *,
        audit_sink: Any = None,
        audit_journal: BodyTaskAuditJournal | None = None,
        audit_path: str | Path | None = None,
    ) -> None:
        self.body = body
        self.audit_sink = audit_sink
        if audit_journal is not None:
            self.audit_journal = audit_journal
        else:
            root = getattr(body, "project_root", None)
            if audit_path is None:
                base = Path(root) if root is not None else Path.home() / ".pika_pc"
                audit_path = base / "data" / "body_task_audit" / "journal.jsonl"
            self.audit_journal = BodyTaskAuditJournal(audit_path)
        self.audit_records: list[dict[str, Any]] = []

    def _validate_action(self, action: Any) -> str:
        """Validate type and emptiness before set membership (unhashable-safe)."""
        if not isinstance(action, str):
            raise ValueError("action_must_be_string")
        if not action.strip():
            raise ValueError("action_must_be_non_empty")
        if action not in self.ALLOWED:
            raise ValueError("action_not_allowlisted")
        return action

    def dispatch(self, task: dict[str, Any]) -> dict[str, Any]:
        started = time.time()
        if not isinstance(task, dict):
            return self._reject("task_not_object", started)
        task_id = task.get("task_id")
        action_value = task.get("action")
        payload = task.get("payload", {})
        if not isinstance(task_id, str) or not 1 <= len(task_id) <= 128:
            return self._reject("invalid_task_id", started)

        try:
            action = self._validate_action(action_value)
        except ValueError as exc:
            return self._reject(str(exc), started, task_id)

        try:
            encoded = json.dumps(
                task, ensure_ascii=False, sort_keys=True, allow_nan=False
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            return self._reject("task_not_json_serializable", started, task_id)
        if len(encoded) > self.MAX_TASK_BYTES:
            return self._reject("task_size_limit", started, task_id)

        if not isinstance(payload, dict):
            return self._reject("payload_not_object", started, task_id)

        try:
            if action == "status":
                result = self.body.status()
            elif action == "workspace.list":
                result = self.body.list_workspace(limit=payload.get("limit", 300))
            elif action == "workspace.read":
                result = self.body.read_workspace_file(self._required_path(payload))
            elif action == "workspace.create":
                path = self._required_path(payload)
                content = payload.get("content")
                if not isinstance(content, str):
                    raise ValueError("content must be a string")
                result = self.body.create_workspace_file(path, content)
            elif action == "sandbox.tests":
                global_attested = os.getenv("PIKA_GLOBAL_ATTESTED_MODE", "").strip().lower()
                if global_attested in {"1", "true", "yes", "required", "enforced"}:
                    result = {
                        "success": False,
                        "stage": "global_attested_mode_required",
                        "execution_started": False,
                        "sandboxed": False,
                        "attested": False,
                        "promotion_allowed": False,
                        "trust": "UNVERIFIED_LOCAL",
                        "message": "Local sandbox execution is disabled while global attested mode is required.",
                    }
                    record = self._record(task_id, action, started, False, result)
                    return {
                        "task_id": task_id,
                        "accepted": False,
                        "result": result,
                        "audit": record,
                    }
                sources = payload.get("source_paths")
                tests = payload.get("test_paths")
                if not isinstance(sources, list) or not isinstance(tests, list):
                    raise ValueError("source_paths and test_paths must be lists")
                if payload.get("acknowledge_untrusted_sandbox") is not True:
                    result = {
                        "success": False,
                        "stage": "explicit_acknowledgement_required",
                        "execution_started": False,
                        "sandboxed": False,
                        "attested": False,
                        "promotion_allowed": False,
                        "trust": "UNVERIFIED_LOCAL",
                    }
                    record = self._record(
                        task_id, action, started, False, result
                    )
                    return {
                        "task_id": task_id,
                        "accepted": False,
                        "result": result,
                        "audit": record,
                    }
                else:
                    result = self.body.run_tests(
                        source_paths=sources,
                        test_paths=tests,
                        timeout=payload.get("timeout", 120),
                        acknowledge_untrusted_sandbox=True,
                    )
            else:  # Defensive; _validate_action is the only allow-list gate.
                return self._reject("action_not_allowlisted", started, task_id)

            record = self._record(task_id, action, started, True, result)
            return {
                "task_id": task_id,
                "accepted": True,
                "result": result,
                "audit": record,
            }
        except (TypeError, ValueError, PermissionError, FileNotFoundError, RuntimeError) as exc:
            safe_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            record = self._record(
                task_id, action, started, False, {"error": safe_error}
            )
            return {
                "task_id": task_id,
                "accepted": False,
                "error": safe_error,
                "audit": record,
            }

    @staticmethod
    def _required_path(payload: dict[str, Any]) -> str:
        path = payload.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("payload.path is required")
        return path

    def _reject(
        self, reason: str, started: float, task_id: str = "invalid"
    ) -> dict[str, Any]:
        record = self._record(
            task_id, "rejected", started, False, {"reason": reason}
        )
        return {
            "task_id": task_id,
            "accepted": False,
            "reason": reason,
            "audit": record,
        }

    def _record(
        self,
        task_id: str,
        action: str,
        started: float,
        accepted: bool,
        result: Any,
    ) -> dict[str, Any]:
        material = json.dumps(
            result, ensure_ascii=False, sort_keys=True, default=str,
            allow_nan=False,
        )
        record = {
            "schema": "pika.pc.body.task.audit.v1",
            "task_id": task_id,
            "action": action,
            "accepted": accepted,
            "started_unix": started,
            "finished_unix": time.time(),
            "result_digest_sha256": hashlib.sha256(
                material.encode("utf-8")
            ).hexdigest(),
            "trust": "UNVERIFIED_LOCAL",
            "attested": False,
            "promotion_allowed": False,
        }
        persisted = self.audit_journal.append_record(record)
        self.audit_records.append(persisted)
        if self.audit_sink is not None:
            self.audit_sink(record)
        return persisted

    def verify_audit_journal(self) -> dict[str, Any]:
        return self.audit_journal.verify_journal()
