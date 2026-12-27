"""Run one downloaded Python file inside a locked-down Docker container.

No network, read-only rootfs, non-root, no capabilities, bounded memory, CPU,
processes, output and time. There is deliberately no host fallback: without
Docker nothing is executed. A clean exit is an observation, not verification.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.host.docker_sandbox import MAX_FILE_BYTES, PCDockerSandbox

OUTPUT_LIMIT = 4000


def build_command(image_id: str, input_dir: Path, name: str) -> list[str]:
    return [
        "run", "--rm", "--pull=never", "--name", name, "--log-driver", "none",
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "64",
        "--memory", "512m", "--cpus", "1", "--user", "65532:65532",
        "--mount", f"type=bind,source={input_dir},target=/input,readonly",
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
        "--workdir", "/tmp", "--entrypoint", "python",
        image_id, "-I", "-B", "/input/trial.py",
    ]


def _run_bounded(command: list[str], timeout: int) -> tuple[int | None, str]:
    """Run a command, keeping only the first OUTPUT_LIMIT bytes of output."""
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    kept = bytearray()

    def drain() -> None:
        for chunk in iter(lambda: process.stdout.read(4096), b""):
            kept.extend(chunk[: max(0, OUTPUT_LIMIT - len(kept))])

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        code: int | None = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        code = None
    reader.join(timeout=5)
    return code, kept.decode("utf-8", errors="replace")


def run_trial(path: Path, *, sandbox: PCDockerSandbox, timeout: int = 30) -> dict[str, Any]:
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        return {"file": str(path), "executed": False, "reason": "unsafe_or_missing_file"}
    with tempfile.TemporaryDirectory(prefix="pika-trial-") as temp:
        input_dir = Path(temp)
        input_dir.chmod(0o755)
        shutil.copyfile(path, input_dir / "trial.py")
        (input_dir / "trial.py").chmod(0o644)
        name = "pika-trial-" + uuid.uuid4().hex[:16]
        command = [sandbox.docker_executable,
                   *build_command(sandbox.image_id, input_dir, name)]
        code, output = _run_bounded(command, timeout)
        if code is None:
            subprocess.run([sandbox.docker_executable, "rm", "-f", name],
                           capture_output=True, timeout=30, check=False)
    return {
        "file": str(path), "executed": True, "sandboxed": True,
        "exit_code": code, "timed_out": code is None, "output": output,
        "trust": "UNVERIFIED_LOCAL",
    }


def run_trials(root: Path, paths: list[Path], *, sandbox: PCDockerSandbox | None = None) -> list[dict[str, Any]]:
    sandbox = sandbox or PCDockerSandbox()
    status = sandbox.inspect()
    if not status.get("available"):
        return [{"executed": False, "reason": status.get("stage"), "message": status.get("message")}]
    results = [run_trial(path, sandbox=sandbox) for path in paths]
    log = Path(root) / "data" / "pika_platform_trials.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as handle:
        for result in results:
            row = {"timestamp": datetime.now(timezone.utc).isoformat(), **result}
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return results
