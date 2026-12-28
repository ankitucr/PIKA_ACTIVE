"""Owner-approved application of a verified Phase 60 candidate to live source.

validate -> show diff -> typed confirmation -> backup -> write -> run tests ->
roll back on any new failure.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

# PIKA may never rewrite its own gates, sandbox, secrets or tests.
PROTECTED = ("core/mind/", "core/evolution/", "core/phase36/", "core/host/", "sandbox",
             "core/sandbox_trial.py", "core/platform_learning.py", "core/git_learning_loop.py",
             "core/live_runtime.py", "pika_live.py", "tests/", "conftest.py", ".")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def run_tests(root: Path) -> set[str] | None:
    """Return failing test ids, or None when pytest itself could not run."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider", "-rfE"],
        cwd=root, capture_output=True, text=True, timeout=900,
    )
    if result.returncode not in (0, 1) or " passed" not in result.stdout:
        return None
    return set(re.findall(r"^(?:FAILED|ERROR) (\S+)", result.stdout, re.MULTILINE))


def apply_candidate(root: str | Path, candidate_id: str, *, confirm: Callable[[str], str],
                    tests: Callable[[Path], set[str] | None] = run_tests) -> dict[str, Any]:
    from core.evolution.approval import EvolutionApprovalManager

    root = Path(root).resolve()
    if not re.fullmatch(r"[0-9a-f]{32}", candidate_id):
        return {"success": False, "error": "invalid_candidate_id"}
    knowledge = root / "PIKA_KNOWLEDGE"
    places = [knowledge / "PHASE60_STAGED" / "PHASE37_EXPERIMENTS" / "candidates",
              knowledge / "PHASE37_EXPERIMENTS" / "candidates"]
    candidates = next((p for p in places if (p / candidate_id).is_dir()), None)
    if candidates is None:
        return {"success": False, "error": "candidate_not_found"}
    checked = EvolutionApprovalManager(root, candidates).handle_approval(candidate_id)
    if not checked.get("success"):
        return {"success": False, "error": checked.get("error")}

    folder = candidates / candidate_id
    meta = json.loads((folder / "candidate.json").read_text(encoding="utf-8"))
    target = meta["target"]
    if target.startswith(PROTECTED):
        return {"success": False, "error": "protected_path"}
    live = root / target
    original = live.read_bytes()
    if live.is_symlink() or _sha(original) != meta["base_sha256"]:
        return {"success": False, "error": "live_source_changed_since_candidate_was_made"}
    updated = (Path(meta["workspace"]) / target).read_bytes()
    if _sha(updated) != meta["candidate_sha256"]:
        return {"success": False, "error": "candidate_changed"}

    diff = "".join(difflib.unified_diff(
        original.decode().splitlines(True), updated.decode().splitlines(True),
        f"live/{target}", f"candidate/{target}",
    ))
    if confirm(f"{diff}\nApply karne ke liye '{candidate_id}' type karein: ").strip() != candidate_id:
        return {"success": False, "error": "not_approved"}

    before = tests(root)
    if before is None:
        return {"success": False, "error": "test_suite_cannot_run"}
    backup = root / "data" / "pika_backups" / f"{candidate_id}.py"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(original)
    keep = False
    try:
        temp = live.with_name(live.name + ".pika.tmp")
        temp.write_bytes(updated)
        os.replace(temp, live)
        after = tests(root)
        keep = after is not None and after <= before
    finally:
        if not keep:
            live.write_bytes(original)
    if not keep:
        return {"success": False, "error": "tests_failed_rolled_back"}
    return {"success": True, "target": target, "backup": str(backup)}
