from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

from core.live_runtime import PIKALiveRuntime
from core.phase36.remote_backend import HttpResultAttestationBackend
from core.phase36.result_attestation import (
    ResultBoundSandboxRunner,
    RunAttestationReplayGuard,
    RunResultAttestationTrustPolicy,
)

INTEGRATION_TYPE = "core.phase36.remote_backend.HttpResultAttestationBackend"


def test_local_diagnostics_are_blocked_when_global_mode_is_required(tmp_path, monkeypatch):
    monkeypatch.setenv("PIKA_GLOBAL_ATTESTED_MODE", "true")

    class FakeDiagnostics:
        def __init__(self):
            self.called = False

        def run(self, *args, **kwargs):
            self.called = True
            raise AssertionError("Local diagnostics must not execute.")

    diagnostics = FakeDiagnostics()
    runtime = PIKALiveRuntime(
        tmp_path,
        memory=object(),
        evolution=SimpleNamespace(),
        diagnostics=diagnostics,
    )

    result = runtime.run_local_diagnostics(
        "candidate-1",
        "tests/test_candidate.py",
        acknowledged_not_os_sandboxed=True,
    )

    assert result["stage"] == "global_attested_mode_required"
    assert result["execution_started"] is False
    assert diagnostics.called is False


def test_global_mode_without_runner_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("PIKA_GLOBAL_ATTESTED_MODE", "1")
    for name in (
        "PIKA_RESULT_ATTESTOR_CONFIG",
        "PIKA_RESULT_ATTESTOR_URL",
        "PIKA_RESULT_ATTESTOR_TOKEN_FILE",
        "PIKA_RESULT_ATTESTOR_BACKEND_ID",
        "PIKA_RESULT_ATTESTATION_REPLAY_JOURNAL",
    ):
        monkeypatch.delenv(name, raising=False)

    runtime = PIKALiveRuntime(
        tmp_path,
        memory=object(),
        evolution=SimpleNamespace(),
    )
    result = runtime.verify_attestor_deployment()

    assert result["success"] is False
    assert result["state"] == "BLOCKED_DEPLOYMENT_UNVERIFIED"
    assert result["fallback_allowed"] is False
    assert result["checks"]["runner_available"] is False


def _configured_runtime(tmp_path, monkeypatch, operator_public_key: bytes):
    replay_parent = tmp_path.parent / (tmp_path.name + "-replay")
    replay_parent.mkdir(mode=0o700)
    if os.name == "posix":
        replay_parent.chmod(0o700)
    elif os.name == "nt":
        from core.windows_acl import set_owner_only_acl
        assert set_owner_only_acl(replay_parent)
    replay_path = replay_parent / "consumed.jsonl"
    public_key = bytes.fromhex("11" * 32)
    attestor_id = "prod-attestor-01"
    backend_id = "prod-backend-01"
    image = "registry.example/pika-runner@sha256:" + ("a" * 64)

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, maximum):
            return json.dumps({
                "status": "ready",
                "backend_id": backend_id,
                "attestor_id": attestor_id,
                "integration_type": INTEGRATION_TYPE,
                "runtime": "rootless-podman",
                "runner_image": image,
                "runner_image_digest_pinned": True,
                "replay_nonce_store_persistent": True,
                "public_key_sha256": hashlib.sha256(public_key).hexdigest(),
                "network_isolation": "none",
            }).encode("utf-8")

    monkeypatch.setattr(
        "urllib.request.urlopen", lambda request, timeout: FakeResponse()
    )
    monkeypatch.setattr(
        "core.phase36.operator_approval.load_operator_approval_trust_policy",
        lambda *args, **kwargs: SimpleNamespace(
            purpose="PRODUCTION_PROMOTION",
            _keys={"owner-01": operator_public_key},
        ),
    )
    monkeypatch.setenv("PIKA_GLOBAL_ATTESTED_MODE", "1")
    monkeypatch.setenv(
        "PIKA_OPERATOR_APPROVAL_TRUST_CONFIG",
        str(tmp_path.parent / "approvers.json"),
    )

    trust = RunResultAttestationTrustPolicy({
        attestor_id: {
            "public_key_hex": public_key.hex(),
            "backend_ids": [backend_id],
        }
    })
    backend = HttpResultAttestationBackend(
        "https://attestor.example/v1/run",
        tmp_path.parent / "attestor-token.txt",
        backend_id=backend_id,
    )
    guard = RunAttestationReplayGuard(replay_path, project_root=tmp_path)
    runner = ResultBoundSandboxRunner(
        backend=backend,
        trust_policy=trust,
        replay_guard=guard,
    )
    return PIKALiveRuntime(
        tmp_path,
        memory=object(),
        evolution=SimpleNamespace(),
        result_runner=runner,
    )


def test_configured_deployment_is_verified_offline_with_fake_health_response(
    tmp_path, monkeypatch
):
    runtime = _configured_runtime(
        tmp_path, monkeypatch, bytes.fromhex("22" * 32)
    )

    result = runtime.verify_attestor_deployment()

    assert result["success"] is True, result
    assert result["state"] == "VERIFIED"
    assert all(result["checks"].values())


def test_attestor_approver_key_overlap_is_rejected(tmp_path, monkeypatch):
    runtime = _configured_runtime(
        tmp_path, monkeypatch, bytes.fromhex("11" * 32)
    )

    result = runtime.verify_attestor_deployment()

    assert result["success"] is False
    assert result["state"] == "BLOCKED_DEPLOYMENT_UNVERIFIED"
    assert result["checks"]["approver_attestor_key_separation"] is False
    assert result["fallback_allowed"] is False
