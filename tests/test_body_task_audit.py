from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.host.body_task_audit import BodyTaskAuditError, BodyTaskAuditJournal


def _journal(tmp_path: Path) -> BodyTaskAuditJournal:
    return BodyTaskAuditJournal(tmp_path / "private-audit" / "events.jsonl")


def test_append_and_verify_hash_chain(tmp_path):
    journal = _journal(tmp_path)

    first = journal.append_record({"task_id": "one", "accepted": True})
    second = journal.append_record({"task_id": "two", "accepted": False})
    report = journal.verify_journal()

    assert first["prev_hash"] == "0" * 64
    assert second["prev_hash"] == first["entry_hash"]
    assert report["valid"] is True
    assert report["entries"] == 2
    assert report["last_hash"] == second["entry_hash"]


def test_tampered_record_is_detected(tmp_path):
    journal = _journal(tmp_path)
    journal.append_record({"task_id": "one", "accepted": True})
    rows = journal.path.read_text(encoding="utf-8").splitlines()
    row = json.loads(rows[0])
    row["accepted"] = False
    journal.path.write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="utf-8")

    report = journal.verify_journal()
    assert report["valid"] is False
    assert report["errors"]


def test_partial_write_is_detected(tmp_path):
    journal = _journal(tmp_path)
    journal.path.write_bytes(b'{"partial":')
    if os.name == "posix":
        journal.path.chmod(0o600)

    report = journal.verify_journal()
    assert report["valid"] is False
    assert "partial" in report["errors"][0].lower()


def test_symlink_journal_path_is_rejected(tmp_path):
    target = tmp_path / "target.jsonl"
    target.write_text("", encoding="utf-8")
    link = tmp_path / "linked.jsonl"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this runner.")

    with pytest.raises(BodyTaskAuditError, match="Symlink"):
        BodyTaskAuditJournal(link)


@pytest.mark.skipif(os.name == "nt", reason="Windows byte-range lock contention is covered by the Windows lock suite.")
def test_concurrent_appends_are_serialized(tmp_path):
    journal = _journal(tmp_path)

    def append(number: int):
        return journal.append_record({"task_id": f"task-{number:03d}"})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(append, range(30)))

    report = journal.verify_journal()
    assert report["valid"] is True
    assert report["entries"] == 30


def test_reserved_hash_fields_are_rejected(tmp_path):
    journal = _journal(tmp_path)
    with pytest.raises(ValueError, match="reserved"):
        journal.append_record({"task_id": "forged", "entry_hash": "0" * 64})
