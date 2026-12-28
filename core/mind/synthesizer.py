"""Program synthesis from examples: PIKA writes a tool by search, not by a model.

Chains of known functions are enumerated shortest first. Chains that behave
identically on the examples are pruned. If no single chain works, an if/else of
two chains is tried, each branch backed by at least two examples. The last
example is held out from the search and must also pass.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from core.host.docker_sandbox import PCDockerSandbox
from core.mind.operators import block, expand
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
    wanted = [key(e[1]) for e in examples]
    seen = {key(inputs)}
    frontier = [([], inputs)]
    known = [([], [key(v) for v in inputs])]
    predicates = {i for i, item in enumerate(primitives) if item.get("predicate")}
    deadline = time.monotonic() + budget
    for _ in range(depth):
        nxt = []
        for chain, values in frontier:
            for index, fn in functions:
                if time.monotonic() > deadline or len(seen) > 20000:
                    return branch(functions, predicates, known, inputs, wanted)
                try:
                    out = apply(fn, values)
                    signature = key(out)
                except BaseException:
                    continue
                steps = chain + [index]
                keys = [key(v) for v in out]
                if keys == wanted:
                    return {"chain": steps}
                if signature not in seen:
                    seen.add(signature)
                    nxt.append((steps, out))
                    known.append((steps, keys))
        frontier = nxt
    return branch(functions, predicates, known, inputs, wanted)

def branch(functions, predicates, known, inputs, wanted):
    last = len(wanted) - 1
    for index, fn in functions:
        if index not in predicates:
            continue
        try:
            mask = [bool(v) for v in apply(fn, inputs)]
        except BaseException:
            continue
        sides = [[i for i in range(last) if mask[i] is side] for side in (True, False)]
        if min(len(s) for s in sides) < 2:
            continue
        picked = []
        for side in sides:
            picked.append(next((c for c, k in known if all(k[i] == wanted[i] for i in side)), None))
        if None in picked:
            continue
        chosen = picked[0 if mask[last] else 1]
        outputs = dict((tuple(c), k) for c, k in known)
        if outputs[tuple(chosen)][last] == wanted[last]:
            return {"if": index, "then": picked[0], "else": picked[1]}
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
    primitives = expand(primitives, examples)
    trusted = [p for p in primitives if p["trusted"]]
    space: dict[str, Any] = {}
    exec(SEARCH, space)
    found = space["search"](trusted, examples, depth, budget)
    if found is not None:
        return _steps(trusted, found)
    if len(trusted) == len(primitives):
        return None
    payload = json.dumps([primitives, examples, depth, budget])
    script = (SEARCH + f"\nfound = search(*json.loads({payload!r}))\n"
              f"print({MARK!r} + json.dumps(found))\n")
    ok, found = _run(script, sandbox)
    return _steps(primitives, found) if ok and found is not None else None


def _steps(primitives: list[dict], found: dict) -> list[dict]:
    """Turn a search result into blocks; an if/else becomes a single block."""
    if "chain" in found:
        return [primitives[i] for i in found["chain"]]
    parts = [primitives[found["if"]]]
    bodies = []
    for side in ("then", "else"):
        rows = []
        for index in found[side]:
            rows.append(f"x = f{len(parts)}(x)")
            parts.append(primitives[index])
        bodies.append("\n".join("    " + row for row in rows + ["return x"]))
    name = f"if_{parts[0]['name']}"
    return [block(name, f"if f0(x):\n{bodies[0]}\nelse:\n{bodies[1]}",
                  inner=parts, origin="branch")]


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
