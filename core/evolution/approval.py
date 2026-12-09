from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .risk_classifier import EvolutionRiskClassifier


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class EvolutionApprovalManager:
    """Hash-bound local acknowledgement and production approval preflight.

    This manager never promotes source. Global Tier 2/3 decisions remain blocked
    until the existing signed operator-approval and independent attestation
    services consume the exact returned payload.
    """

    def __init__(self, project_root: str | Path, candidate_root: str | Path) -> None:
        self.root = Path(project_root).expanduser().resolve(strict=True)
        self.candidates = Path(candidate_root).expanduser().resolve(strict=True)
        self.journal = self.root / "PIKA_KNOWLEDGE" / "PHASE60_APPROVALS.jsonl"
        self.local_free_experimentation = os.getenv("PIKA_LOCAL_FREE_EXPERIMENTATION", "1").lower() in {
            "1", "true", "yes", "on"
        }
        self.mode = os.getenv("PIKA_EVOLUTION_MODE", "local").lower()

    def handle_approval(self, candidate_id: str) -> dict[str, Any]:
        if not isinstance(candidate_id, str) or not re.fullmatch(r"[0-9a-f]{32}", candidate_id):
            return {"success": False, "error": "invalid_candidate_id", "promotion_allowed": False}
        try:
            entry = self.candidates / candidate_id
            if entry.is_symlink():
                raise ValueError("candidate directory symlink rejected")
            candidate_root = entry.resolve(strict=True)
            candidate_root.relative_to(self.candidates)
            metadata_path = candidate_root / "candidate.json"
            if metadata_path.is_symlink() or not metadata_path.is_file():
                raise ValueError("candidate metadata missing or unsafe")
            metadata_raw = metadata_path.read_bytes()
            metadata = json.loads(metadata_raw.decode("utf-8"))
            if metadata.get("candidate_id") != candidate_id or metadata.get("schema") != "pika.phase37.candidate.v1":
                raise ValueError("candidate metadata identity/schema mismatch")
            phase60 = metadata.get("phase60")
            if not isinstance(phase60, dict) or phase60.get("schema") != "pika.phase60.verified-candidate.v1":
                raise ValueError("candidate is not a Phase 60 verified candidate")
            if phase60.get("promotion_allowed") is not False or phase60.get("trust") != "UNVERIFIED_LOCAL":
                raise ValueError("candidate trust/promotion fields are not valid")
            workspace = Path(metadata["workspace"]).resolve(strict=True)
            workspace.relative_to(candidate_root)
            target = PurePosixPath(metadata["target"])
            if (target.is_absolute() or target.suffix != ".py"
                    or any(part in {"", ".", ".."} or part.startswith(".") for part in target.parts)):
                raise ValueError("candidate target path is unsafe")
            target_file = workspace.joinpath(*target.parts)
            if target_file.is_symlink() or not target_file.is_file():
                raise ValueError("candidate source missing or unsafe")
            candidate_hash = _sha(target_file.read_bytes())
            if candidate_hash != phase60.get("candidate_sha256") or candidate_hash != metadata.get("candidate_sha256"):
                raise ValueError("candidate hash binding mismatch")
            test_hashes = phase60.get("test_hashes")
            if not isinstance(test_hashes, dict) or not test_hashes:
                raise ValueError("test hash manifest missing")
            for relative, digest in test_hashes.items():
                rel = PurePosixPath(relative)
                if rel.is_absolute() or any(part in {"", ".", ".."} or part.startswith(".") for part in rel.parts):
                    raise ValueError("unsafe test path in manifest")
                file = workspace.joinpath(*rel.parts)
                if file.is_symlink() or not file.is_file() or _sha(file.read_bytes()) != digest:
                    raise ValueError("test manifest hash mismatch")
            test_manifest_hash = _sha(_canonical(test_hashes))
            if test_manifest_hash != phase60.get("test_manifest_hash"):
                raise ValueError("test manifest identity mismatch")
            risk = phase60.get("risk_classification")
            fitness = phase60.get("fitness_gate")
            if not isinstance(risk, dict) or not isinstance(fitness, dict) or fitness.get("passed") is not True:
                raise ValueError("risk or fitness report missing/failed")
            expected_risk = EvolutionRiskClassifier(project_root=self.root).classify([{"path": metadata["target"]}])
            if risk.get("classification") != expected_risk.get("classification") or risk.get("tier") != expected_risk.get("tier"):
                raise ValueError("risk classification no longer matches the exact target")
            attestation = phase60.get("attestation")
            if attestation != "NOT_ATTESTED_LOCAL_RUN" and not isinstance(attestation, dict):
                raise ValueError("attestation report malformed")
            green_report_sha = phase60.get("green_report_sha256")
            if not isinstance(green_report_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", green_report_sha):
                raise ValueError("GREEN verification report hash missing or invalid")
            fitness_sha = _sha(_canonical(fitness))
            risk_sha = _sha(_canonical(risk))
            attestation_sha = _sha(_canonical(attestation))
            payload = {
                "schema": "pika.phase60.approval-binding.v1",
                "candidate_id": candidate_id,
                "candidate_hash": candidate_hash,
                "test_manifest_hash": test_manifest_hash,
                "risk_classification": risk,
                "risk_classification_sha256": risk_sha,
                "fitness_report_sha256": fitness_sha,
                "green_report_sha256": green_report_sha,
                "attestation_report_sha256": attestation_sha,
                "candidate_metadata_sha256": _sha(metadata_raw),
            }
            payload_hash = _sha(_canonical(payload))
            classifier = EvolutionRiskClassifier()
            promotion_tier = classifier.promotion_tier(risk, mode=self.mode)
            if self.mode == "local":
                acknowledged = self.local_free_experimentation
                state = "LOCAL_EXPERIMENT_ACKNOWLEDGED" if acknowledged else "LOCAL_EXPERIMENTATION_FLAG_DISABLED"
                next_gate = "NO_SOURCE_PROMOTION_LOCAL_EXPERIMENT_ONLY"
                promotion_allowed = False
            else:
                acknowledged = True
                if risk.get("tier") == 1:
                    state = "CLI_ACKNOWLEDGED_GLOBAL_POLICY_GATE_REQUIRED"
                elif risk.get("tier") == 2:
                    state = "CLI_ACKNOWLEDGED_PENDING_SIGNED_OPERATOR_APPROVAL"
                else:
                    state = "CLI_ACKNOWLEDGED_PENDING_SIGNED_APPROVAL_AND_INDEPENDENT_ATTESTATION"
                next_gate = promotion_tier
                promotion_allowed = False
            record = {
                **payload,
                "approval_payload_sha256": payload_hash,
                "mode": self.mode,
                "local_free_experimentation": self.local_free_experimentation,
                "acknowledged": acknowledged,
                "state": state,
                "promotion_tier": promotion_tier,
                "next_gate": next_gate,
                "promotion_allowed": promotion_allowed,
                "recorded_at": time.time(),
            }
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            with self.journal.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            return {"success": True, **record}
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return {"success": False, "error": str(exc)[:500], "promotion_allowed": False}
