from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pika_live
from core.live_runtime import PIKALiveRuntime


class FakeEvolution:
    def cycle(self):
        return {}


def test_runtime_dispatches_pc_tasks_through_router_and_audit(tmp_path, monkeypatch):
    class FakePCBody:
        def __init__(self, root):
            self.project_root = Path(root)

        def status(self):
            return {"state": "READY", "trust": "UNVERIFIED_LOCAL"}

    monkeypatch.setattr("core.host.pc_body.PCBodyRuntime", FakePCBody)
    runtime = PIKALiveRuntime(
        tmp_path,
        memory=object(),
        evolution=FakeEvolution(),
    )

    result = runtime.dispatch_body_task({
        "task_id": "runtime-task",
        "action": "status",
        "payload": {},
    })

    assert result["accepted"] is True
    assert runtime.verify_body_task_audit_journal()["valid"] is True


def test_pc_cli_defaults_to_read_only_status_and_uses_runtime_router(capsys):
    class FakeRuntime:
        def __init__(self):
            self.tasks = []

        def dispatch_body_task(self, task):
            self.tasks.append(task)
            return {"accepted": True, "result": {"state": "READY"}}

    runtime = FakeRuntime()
    asyncio.run(pika_live._handle_command(runtime, "/pc"))

    assert runtime.tasks[0]["action"] == "status"
    assert runtime.tasks[0]["payload"] == {}
    output = capsys.readouterr().out
    assert '"accepted": true' in output


def test_pc_cli_workspace_action_is_allowlisted_and_argument_scoped(capsys):
    class FakeRuntime:
        def __init__(self):
            self.task = None

        def dispatch_body_task(self, task):
            self.task = task
            return {"accepted": True}

    runtime = FakeRuntime()
    asyncio.run(pika_live._handle_command(runtime, "/pc workspace.read notes/today.txt"))

    assert runtime.task["action"] == "workspace.read"
    assert runtime.task["payload"] == {"path": "notes/today.txt"}
    capsys.readouterr()


def test_evolve_cli_prints_full_live_analysis(capsys):
    live_analysis = {
        "live_events_analyzed": 3,
        "strategy_reliability": {"strategies": {"direct": {"success_rate": 1.0}}},
        "diagnostic_analysis": {"events_analyzed": 3},
        "latency_profile": {"strategies": {"direct": {"median_ms": 5.0}}},
    }

    class FakeRuntime:
        def evolve(self):
            return {"live_analysis": live_analysis}

    asyncio.run(pika_live._handle_command(FakeRuntime(), "/evolve"))
    output = capsys.readouterr().out
    rendered = json.loads(output.split("\n", 2)[2])
    assert rendered["live_analysis"] == live_analysis


def test_evolve_runtime_returns_all_live_analysis_reports(tmp_path, monkeypatch):
    runtime = PIKALiveRuntime(
        tmp_path,
        memory=object(),
        evolution=FakeEvolution(),
    )
    monkeypatch.setattr(runtime, "_live_observations", lambda: [{
        "observation": {
            "kind": "brain_execution",
            "origin": "live",
            "event_id": "event-1",
            "strategy": "direct",
            "latency_ms": 5.0,
            "evaluation_passed": True,
            "outcome_status": "SUCCEEDED",
        }
    }])
    monkeypatch.setattr(runtime, "_run_verified_self_improvement", lambda: {})
    monkeypatch.setattr(runtime, "_run_capability_pipeline", lambda: {})

    result = runtime.evolve()
    analysis = result["live_analysis"]

    assert analysis["live_events_analyzed"] == 1
    assert "strategies" in analysis["strategy_reliability"]
    assert analysis["diagnostic_analysis"]["events_analyzed"] == 1
    assert analysis["latency_profile"]["strategies"]["direct"]["median_ms"] == 5.0
