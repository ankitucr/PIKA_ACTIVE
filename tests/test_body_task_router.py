from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.host.body_task_router import BodyTaskRouter


class FakeBody:
    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def status(self):
        self.calls.append(("status", {}))
        return {"state": "READY", "trust": "UNVERIFIED_LOCAL"}

    def list_workspace(self, *, limit: int = 300):
        self.calls.append(("workspace.list", {"limit": limit}))
        return {"success": True, "entries": [], "limit": limit}

    def read_workspace_file(self, path: str):
        self.calls.append(("workspace.read", {"path": path}))
        return {"success": True, "path": path, "content": "sample"}

    def create_workspace_file(self, path: str, content: str):
        self.calls.append(("workspace.create", {"path": path, "content": content}))
        return {"success": True, "path": path, "overwritten": False}

    def run_tests(self, **kwargs):
        self.calls.append(("sandbox.tests", kwargs))
        return {
            "success": True,
            "trust": "UNVERIFIED_LOCAL",
            "attested": False,
            "promotion_allowed": False,
        }


def _router(tmp_path: Path) -> tuple[BodyTaskRouter, FakeBody]:
    body = FakeBody(tmp_path)
    return BodyTaskRouter(body, audit_path=tmp_path / "audit" / "body.jsonl"), body


def _task(action: Any, payload: dict[str, Any] | None = None):
    return {"task_id": "test-task-001", "action": action, "payload": payload or {}}


@pytest.mark.parametrize("action", [[], {}, set(), None, 7, 2.5, True])
def test_unhashable_and_non_string_actions_are_rejected_and_audited(tmp_path, action):
    router, body = _router(tmp_path)

    result = router.dispatch(_task(action))

    assert result["accepted"] is False
    assert result["reason"] == "action_must_be_string"
    assert result["audit"]["action"] == "rejected"
    assert result["audit"]["accepted"] is False
    assert result["audit"]["entry_hash"]
    assert body.calls == []
    verified = router.verify_audit_journal()
    assert verified["valid"] is True
    assert verified["entries"] == 1


def test_empty_and_unknown_actions_are_rejected(tmp_path):
    router, _ = _router(tmp_path)

    empty = router.dispatch(_task("  "))
    unknown = router.dispatch(_task("shell.exec"))

    assert empty["reason"] == "action_must_be_non_empty"
    assert unknown["reason"] == "action_not_allowlisted"
    assert router.verify_audit_journal()["entries"] == 2


def test_status_is_allowlisted_and_local_trust_is_unverified(tmp_path):
    router, body = _router(tmp_path)

    result = router.dispatch(_task("status"))

    assert result["accepted"] is True
    assert result["result"]["trust"] == "UNVERIFIED_LOCAL"
    assert result["result"]["state"] == "READY"
    assert body.calls == [("status", {})]
    assert router.verify_audit_journal()["valid"] is True


def test_sandbox_acknowledgement_is_mandatory_and_local_results_stay_untrusted(tmp_path, monkeypatch):
    monkeypatch.delenv("PIKA_GLOBAL_ATTESTED_MODE", raising=False)
    router, body = _router(tmp_path)
    payload = {"source_paths": ["core/example.py"], "test_paths": ["tests/test_example.py"]}

    blocked = router.dispatch(_task("sandbox.tests", payload))
    assert blocked["accepted"] is False
    assert blocked["result"]["stage"] == "explicit_acknowledgement_required"
    assert blocked["result"]["trust"] == "UNVERIFIED_LOCAL"
    assert body.calls == []

    allowed = router.dispatch(_task(
        "sandbox.tests",
        {**payload, "acknowledge_untrusted_sandbox": True},
    ))
    assert allowed["accepted"] is True
    assert allowed["result"]["trust"] == "UNVERIFIED_LOCAL"
    assert allowed["result"]["attested"] is False
    assert allowed["result"]["promotion_allowed"] is False
    assert body.calls[0][1]["acknowledge_untrusted_sandbox"] is True


def test_optional_audit_sink_receives_record_after_durable_append(tmp_path):
    observed = []
    body = FakeBody(tmp_path)
    router = BodyTaskRouter(
        body,
        audit_sink=observed.append,
        audit_path=tmp_path / "audit" / "body.jsonl",
    )

    result = router.dispatch(_task("status"))

    assert len(observed) == 1
    assert observed[0]["task_id"] == "test-task-001"
    assert result["audit"]["entry_hash"]
    assert router.verify_audit_journal()["valid"] is True

def test_global_attested_mode_blocks_local_sandbox_even_with_ack(tmp_path, monkeypatch):
    monkeypatch.setenv("PIKA_GLOBAL_ATTESTED_MODE", "1")
    router, body = _router(tmp_path)

    result = router.dispatch(_task(
        "sandbox.tests",
        {
            "source_paths": ["core/example.py"],
            "test_paths": ["tests/test_example.py"],
            "acknowledge_untrusted_sandbox": True,
        },
    ))

    assert result["accepted"] is False
    assert result["result"]["stage"] == "global_attested_mode_required"
    assert result["result"]["execution_started"] is False
    assert result["result"]["trust"] == "UNVERIFIED_LOCAL"
    assert body.calls == []
    assert router.verify_audit_journal()["entries"] == 1
