import json
from pathlib import Path

import pytest

from core import platform_learning as pl
from core import sandbox_trial


def fake_fetch(url: str, limit: int) -> bytes:
    if "/api/spaces?" in url:
        return json.dumps([{"id": "alice/agent", "sha": "abc", "tags": ["license:mit"]}]).encode()
    if "/api/spaces/alice/agent/tree/abc" in url:
        return json.dumps([
            {"type": "file", "path": "app.py", "size": 20},
            {"type": "file", "path": "model.pkl", "size": 20},
            {"type": "file", "path": "../escape.py", "size": 20},
            {"type": "file", "path": "nul.py", "size": 20},
        ]).encode()
    if url.endswith("/spaces/alice/agent/resolve/abc/app.py"):
        return b"def plan_agent():\n    return 1\n"
    raise AssertionError(f"unexpected url {url}")


def test_learns_only_safe_source_and_indexes_it(tmp_path: Path):
    learner = pl.PlatformLearner(tmp_path, fetch=fake_fetch)
    report = learner.run_cycle("agent", sources=("hf-spaces",))

    assert report["success"] and report["files_saved"] == 1
    assert report["repositories"][0]["license_id"] == "mit"
    assert (tmp_path / "data/github_code_corpus/hf-spaces__alice/agent/app.py").is_file()
    assert report["lexical_index"]["indexed"] == 1
    assert report["trials"] == []


def test_one_failing_source_does_not_stop_the_cycle(tmp_path: Path):
    def fetch(url, limit):
        if "gitlab.com" in url:
            raise OSError("offline")
        return fake_fetch(url, limit)

    report = pl.PlatformLearner(tmp_path, fetch=fetch).run_cycle("agent", sources=("gitlab", "hf-spaces"))
    assert report["success"]
    assert report["errors"] and "gitlab" in report["errors"][0]


@pytest.mark.parametrize("url", ["http://huggingface.co/x", "https://evil.test/x", "https://huggingface.co.evil.test/x"])
def test_urls_outside_platforms_are_blocked(url):
    with pytest.raises(ValueError):
        pl._check_url(url)


def test_nothing_runs_without_docker(tmp_path: Path):
    class NoDocker:
        def inspect(self):
            return {"available": False, "stage": "docker_cli_missing", "message": "no docker"}

    results = sandbox_trial.run_trials(tmp_path, [tmp_path / "x.py"], sandbox=NoDocker())
    assert results == [{"executed": False, "reason": "docker_cli_missing", "message": "no docker"}]


def test_trial_command_is_locked_down(tmp_path: Path):
    command = sandbox_trial.build_command("sha256:" + "a" * 64, tmp_path, "n")
    for flag in ("--read-only", "--cap-drop", "no-new-privileges", "--pull=never"):
        assert flag in command
    assert command[command.index("--network") + 1] == "none"
