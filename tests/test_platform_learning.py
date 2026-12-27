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


def test_any_git_repo_url_becomes_searchable_facts(tmp_path: Path, monkeypatch):
    import subprocess
    from core import git_learning_loop as git

    source = tmp_path / "upstream"
    source.mkdir()
    (source / "planner.py").write_text(
        "def plan_retry():\n    try:\n        return 1\n    except ValueError:\n        return 0\n"
    )
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "f"]):
        subprocess.run(["git", "-C", str(source), *args], check=True)
    commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"]).decode().strip()
    monkeypatch.setattr(git, "_prepare_repository", lambda url, owner, name: (source, commit))

    learner = pl.PlatformLearner(tmp_path / "pika", fetch=fake_fetch)
    report = learner.run_cycle(urls=("https://bitbucket.org/bob/tool.git",))

    assert report["success"], report["errors"]
    assert report["native_facts"] > 0
    assert (tmp_path / "pika/data/github_code_corpus/bitbucket.org__bob/tool/planner.py").is_file()
    assert (tmp_path / "pika/data/pika_native_engineering_knowledge.json").is_file()


@pytest.mark.parametrize("url", [
    "file:///etc/x/y", "http://github.com/a/b", "https://127.0.0.1/a/b",
    "https://localhost/a/b", "https://user:pw@github.com/a/b", "https://github.com/a/..",
])
def test_unsafe_git_urls_are_rejected(url):
    with pytest.raises(ValueError):
        pl.parse_git_url(url)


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
