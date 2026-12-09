from __future__ import annotations

from core.evolution.resource_governor import ResourceGovernor


def test_snapshot_reports_cpu_memory_disk_and_workload_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ResourceGovernor, "_memory_bytes",
        staticmethod(lambda: (8 * 1024**3, 3 * 1024**3, "test_probe")),
    )
    monkeypatch.setattr(
        ResourceGovernor, "_cpu_load",
        staticmethod(lambda: {"load_average": [0.1, 0.2, 0.3], "cpu_percent": None, "source": "test"}),
    )
    governor = ResourceGovernor(tmp_path)
    result = governor.snapshot()

    assert result["cpu_count"] >= 1
    assert result["ram_total_bytes"] == 8 * 1024**3
    assert result["ram_available_bytes"] == 3 * 1024**3
    assert result["memory_probe"] == "test_probe"
    assert result["disk"]["free_bytes"] is not None
    assert result["active_workload_count"] == 0
    assert result["cpu_load"]["load_average"] == [0.1, 0.2, 0.3]


def test_can_run_rejects_under_pressure_with_specific_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ResourceGovernor, "_memory_bytes",
        staticmethod(lambda: (2 * 1024**3, 32 * 1024**2, "test_probe")),
    )
    monkeypatch.setattr(
        ResourceGovernor, "_cpu_load",
        staticmethod(lambda: {"load_average": [0.0, 0.0, 0.0], "cpu_percent": None, "source": "test"}),
    )
    governor = ResourceGovernor(tmp_path, low_memory_bytes=128 * 1024**2)
    allowed, reason = governor.can_run("repository_scan")
    assert allowed is False
    assert reason == "low_available_memory"


def test_throttle_returns_bounded_recommendations_under_pressure(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ResourceGovernor, "_memory_bytes",
        staticmethod(lambda: (4 * 1024**3, 64 * 1024**2, "test_probe")),
    )
    monkeypatch.setattr(
        ResourceGovernor, "_cpu_load",
        staticmethod(lambda: {"load_average": None, "cpu_percent": None, "source": "unavailable"}),
    )
    governor = ResourceGovernor(tmp_path, low_memory_bytes=128 * 1024**2)
    result = governor.throttle("self_awareness_refresh")
    assert result["under_pressure"] is True
    assert result["batch_size"] == 1
    assert result["concurrency"] == 1
    assert result["delay_seconds"] >= 1.0
    assert result["policy"] == "ADVISORY_BOUNDED_NO_AUTOMATIC_PROCESS_KILL"


def test_workload_context_tracks_active_concurrency(tmp_path):
    governor = ResourceGovernor(tmp_path, max_concurrency=1)
    with governor.workload("test"):
        snapshot = governor.snapshot()
        assert snapshot["active_workload_count"] == 1
        allowed, reason = governor.can_run("another")
        assert allowed is False
        assert reason == "workload_concurrency_limit"
    assert governor.snapshot()["active_workload_count"] == 0


def test_workload_name_validation(tmp_path):
    governor = ResourceGovernor(tmp_path)
    assert governor.can_run("")[0] is False
    assert governor.can_run(None)[1] == "workload_name_required"
