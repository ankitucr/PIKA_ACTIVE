"""Program synthesis from examples: PIKA writes a tool by search, not by a model.

Chains of known functions are enumerated shortest first. Chains that behave
identically on the examples are pruned. The last example is held out from the
search and must also pass, to reject coincidences.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from core.host.docker_sandbox import PCDockerSandbox
from core.sandbox_trial import run_trial

MARK = "PIKA_RESULT="

# Shared verbatim by the in-process path and the sandbox script.
SEARCH = r'''
import copy, json, time

def load(source, name):
    space = {}
    exec(compile(source, name, "exec"), space)
    return space[name]

def key(values):
    text = json.dumps(values, sort_keys=True)
    if len(text) > 4000:
        raise ValueError("value too large")
    return text

def apply(fn, values):
    return [fn(copy.deepcopy(v)) for v in values]

def search(primitives, examples, depth, budget):
    functions = []
    for index, item in enumerate(primitives):
        try:
            functions.append((index, load(item["source"], item["name"])))
        except Exception:
            pass
    train, hidden = examples[:-1], examples[-1]
    inputs = [e[0] for e in examples]
    goal = key([e[1] for e in train])
    seen = {key(inputs)}
    frontier = [([], inputs)]
    deadline = time.monotonic() + budget
    for _ in range(depth):
        nxt = []
        for chain, values in frontier:
            for index, fn in functions:
                if time.monotonic() > deadline or len(seen) > 20000:
                    return None
                try:
                    out = apply(fn, values)
                    signature = key(out)
                except BaseException:
                    continue
                steps = chain + [index]
                if key(out[:-1]) == goal and key([out[-1]]) == key([hidden[1]]):
                    return steps
                if signature not in seen:
                    seen.add(signature)
                    nxt.append((steps, out))
        frontier = nxt
    return None
'''


def check_examples(examples: Any) -> list[list[Any]]:
    if (not isinstance(examples, list) or len(examples) < 3
            or any(not isinstance(e, list) or len(e) != 2 for e in examples)):
        raise ValueError("Give at least 3 examples as [[input, expected_output], ...].")
    if len(json.dumps(examples)) > 4000:
        raise ValueError("Examples are too large.")
    return examples


def _run(script: str, sandbox: PCDockerSandbox | None) -> tuple[bool, Any]:
    """Run a script in Docker and read its single marked JSON line."""
    sandbox = sandbox or PCDockerSandbox()
    status = sandbox.inspect()
    if not status.get("available"):
        return False, status.get("stage")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "trial.py"
        path.write_text(script, encoding="utf-8")
        result = run_trial(path, sandbox=sandbox, timeout=90)
    for line in reversed(result.get("output", "").splitlines()):
        if line.startswith(MARK):
            return True, json.loads(line[len(MARK):])
    return False, result.get("reason") or "no_result_from_sandbox"


def synthesize(examples: list, primitives: list[dict], *, sandbox: PCDockerSandbox | None = None,
               depth: int = 3, budget: float = 30.0) -> list[dict] | None:
    """Return the primitives forming a solution chain, or None.

    Untrusted primitives are searched only inside Docker. Without Docker the
    search uses trusted primitives alone; nothing third party runs on the host.
    """
    check_examples(examples)
    trusted = [p for p in primitives if p["trusted"]]
    space: dict[str, Any] = {}
    exec(SEARCH, space)
    steps = space["search"](trusted, examples, depth, budget)
    if steps is not None:
        return [trusted[i] for i in steps]
    if len(trusted) == len(primitives):
        return None
    payload = json.dumps([primitives, examples, depth, budget])
    script = (SEARCH + f"\nsteps = search(*json.loads({payload!r}))\n"
              f"print({MARK!r} + json.dumps(steps))\n")
    ok, steps = _run(script, sandbox)
    return [primitives[i] for i in steps] if ok and steps is not None else None


def build_tool(steps: list[dict]) -> str:
    """Write a standalone module exposing run(x) for a solution chain."""
    lines = ['"""Tool synthesized by PIKA from examples."""', ""]
    for number, step in enumerate(steps):
        body = "".join(f"    {row}\n" for row in step["source"].rstrip().splitlines())
        lines.append(f"# step {number}: {step['name']} ({step['origin']})")
        lines.append(f"def _make{number}():\n{body}    return {step['name']}\n")
    lines.append("def run(x):")
    lines += [f"    x = _make{n}()(x)" for n in range(len(steps))]
    lines.append("    return x")
    return "\n".join(lines) + "\n"


def run_tool(source: str, value: Any, *, trusted: bool,
             sandbox: PCDockerSandbox | None = None) -> tuple[bool, Any]:
    if trusted:
        space: dict[str, Any] = {}
        try:
            exec(source, space)
            return True, json.loads(json.dumps(space["run"](value)))
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
    script = (source + "\nimport json\n"
              f"print({MARK!r} + json.dumps(run(json.loads({json.dumps(value)!r}))))\n")
    return _run(script, sandbox)
