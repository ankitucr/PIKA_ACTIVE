"""PIKA's own neural intuition, trained only on its own dreams.

Dream: compose random programs from known blocks and run them on random inputs.
Sleep: train a small network to guess, from examples alone, which blocks were
used. Wake: search the most probable programs first, so deeper programs become
reachable. No external model, API or dataset is involved (wake-sleep, as in
DreamCoder style program synthesis).
"""
from __future__ import annotations

import copy
import heapq
import json
import math
import random
import re
import time
from pathlib import Path
from typing import Any

import numpy as np

from .operators import expand
from .primitives import innate

WORDS = ["pika", "Brain", "data", "a", "file.txt", "x@y.com", "one two", "a,b,c", "12", "Level",
         "new_tool", "HELLO", "k-9", "", "report.final.pdf", "hi there friend"]


def family(name: str) -> str:
    """Constant-specific blocks share one output (add_0, add_1 -> add)."""
    return re.sub(r"_\d+(?=$|_)", "", name) if not name.endswith("_percent") else name


def _loaded(blocks: list[dict]) -> list[tuple[str, Any]]:
    result = []
    for item in blocks:
        if not item["trusted"]:
            continue  # this module runs in-process: never third-party code
        space: dict[str, Any] = {}
        exec(item["source"], space)
        result.append((item["name"], space[item["name"]]))
    return result


def _key(values: Any) -> str:
    text = json.dumps(values, sort_keys=True, allow_nan=False)
    if len(text) > 600:
        raise ValueError("too large")
    return text


# perception ----------------------------------------------------------------
def _describe(value: Any) -> list[float]:
    kinds = [isinstance(value, t) for t in (bool, int, float, str, list, dict)]
    size = len(value) if isinstance(value, (str, list, dict)) else 0
    number = value if isinstance(value, (int, float)) else 0
    text = value if isinstance(value, str) else ""
    items = value if isinstance(value, list) else []
    return [float(k) for k in kinds] + [
        min(size, 20) / 20, math.copysign(math.log1p(abs(number)), number) / 10,
        float(number < 0), float(" " in text), float(any(c in text for c in ",._-@")),
        float(text.isupper()), float(text.islower()), float(text.isdigit()),
        float(bool(items) and all(isinstance(v, int) for v in items)),
        float(bool(items) and all(isinstance(v, str) for v in items)),
        float(bool(items) and all(isinstance(v, (list, dict)) for v in items)),
    ]


def _relate(given: Any, got: Any) -> list[float]:
    a, b = json.dumps(given), json.dumps(got)
    same_kind = type(given) is type(got)
    sized = isinstance(given, (str, list)) and isinstance(got, (str, list))
    number = all(isinstance(v, (int, float)) for v in (given, got))
    return [float(v) for v in (
        same_kind, given == got, a.lower() == b.lower(), b.strip('[]"') in a,
        sized and len(got) < len(given), sized and len(got) == len(given),
        sized and len(got) > len(given), sized and same_kind and got == given[::-1],
        number and got > given, number and got < given,
        number and given != 0 and got % given == 0,
        isinstance(given, list) and got in given,
        isinstance(got, list) and isinstance(given, list) and all(v in given for v in got),
    )]


def features(examples: list) -> np.ndarray:
    rows = [_describe(a) + _describe(b) + _relate(a, b) for a, b in examples]
    return np.mean(np.array(rows, dtype=np.float32), axis=0)


# dreaming ------------------------------------------------------------------
def random_input(rng: random.Random) -> Any:
    def number():
        return rng.randint(-20, 100)

    def word():
        return rng.choice(WORDS)

    return rng.choice([
        number, word,
        lambda: [number() for _ in range(rng.randint(2, 5))],
        lambda: [word() for _ in range(rng.randint(2, 4))],
        lambda: [number(), rng.randint(1, 12)],
        lambda: [[number() for _ in range(2)] for _ in range(2)],
    ])


def dream(rng: random.Random, blocks: list[tuple[str, Any]], length: int,
          weights: list[float] | None = None) -> tuple[list, list] | None:
    """One imagined task: a random program and the examples it produces."""
    make = random_input(rng)
    values = [make() for _ in range(4)]
    current, names = values, []
    for _ in range(length):
        for _attempt in range(30):
            name, fn = rng.choices(blocks, weights)[0] if weights else rng.choice(blocks)
            try:
                out = [fn(copy.deepcopy(v)) for v in current]
                if _key(out) == _key(current) or len({_key(v) for v in out}) < 2:
                    continue
            except Exception:
                continue
            current, names = out, names + [name]
            break
        else:
            return None
    return [[a, b] for a, b in zip(values, current)], names


# sleeping ------------------------------------------------------------------
class Guide:
    def __init__(self, names: list[str], weights: list[np.ndarray]) -> None:
        self.names, self.weights = names, weights

    def probabilities(self, examples: list) -> dict[str, float]:
        w1, b1, w2, b2 = self.weights
        hidden = np.maximum(features(examples) @ w1 + b1, 0)
        out = 1 / (1 + np.exp(-(hidden @ w2 + b2)))
        return dict(zip(self.names, out.tolist()))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, names=np.array(self.names), **{f"w{i}": w for i, w in enumerate(self.weights)})

    @classmethod
    def load(cls, path: Path) -> "Guide | None":
        if not path.is_file():
            return None
        with np.load(path, allow_pickle=False) as data:
            return cls(data["names"].tolist(), [data[f"w{i}"] for i in range(4)])


def train(samples: int = 60_000, *, epochs: int = 30, seed: int = 0,
          experience: list[tuple[list, set[str]]] | None = None,
          focus: dict[str, float] | None = None) -> Guide:
    rng = random.Random(seed)
    blocks = _loaded(expand(innate(), [[[2, ",", " "], "."]] * 3))
    weights_of = [focus.get(family(n), 1.0) for n, _ in blocks] if focus else None
    xs, labels = [], []
    # Real solved tasks are replayed so a few of them are not drowned by dreams.
    for examples, used in experience or []:
        known = {family(n) for n, _ in blocks}
        for _ in range(max(1, samples // 1000)):
            xs.append(features(examples))
            labels.append(used & known)
    replayed = len(xs)
    for _ in range(samples * 3):
        task = dream(rng, blocks, rng.choice((1, 2, 2, 3, 3, 4)), weights_of)
        if task:
            xs.append(features(task[0]))
            labels.append({family(n) for n in task[1]})
        if len(xs) - replayed >= samples:
            break
    names = sorted({family(n) for n, _ in blocks})
    index = {n: i for i, n in enumerate(names)}
    x = np.array(xs)
    y = np.zeros((len(xs), len(names)), dtype=np.float32)
    for row, used in enumerate(labels):
        y[row, [index[n] for n in used]] = 1

    gen = np.random.default_rng(seed)
    hidden = 128
    weights = [gen.normal(0, (2 / x.shape[1]) ** 0.5, (x.shape[1], hidden)).astype(np.float32),
               np.zeros(hidden, np.float32),
               gen.normal(0, 0.05, (hidden, len(names))).astype(np.float32),
               np.full(len(names), -4.0, np.float32)]
    momentum = [np.zeros_like(w) for w in weights]
    velocity = [np.zeros_like(w) for w in weights]
    step = 0
    for _ in range(epochs):
        order = gen.permutation(len(x))
        for start in range(0, len(x), 128):
            batch = order[start:start + 128]
            w1, b1, w2, b2 = weights
            h = np.maximum(x[batch] @ w1 + b1, 0)
            error = (1 / (1 + np.exp(-np.clip(h @ w2 + b2, -30, 30))) - y[batch]) / len(batch)
            back = (error @ w2.T) * (h > 0)
            grads = [x[batch].T @ back, back.sum(0), h.T @ error, error.sum(0)]
            step += 1
            for w, g, m, v in zip(weights, grads, momentum, velocity):
                m += 0.1 * (g - m)
                v += 0.001 * (g * g - v)
                w -= 0.003 * (m / (1 - 0.9 ** step)) / (np.sqrt(v / (1 - 0.999 ** step)) + 1e-8)
    return Guide(names, weights)


# waking --------------------------------------------------------------------
def guided_search(examples: list, blocks: list[dict], guide: Guide | None, *,
                  depth: int = 4, budget: float = 20.0) -> list[str] | None:
    """Best-first search: cheapest (most probable) programs are tried first.

    guide=None gives every block equal cost, which is the unguided baseline.
    A program is accepted only if it passes every example.
    """
    functions = _loaded(blocks)
    chance = guide.probabilities(examples) if guide else {}
    costs = [1 - math.log(max(chance.get(family(n), 0.01), 0.01)) if guide else 1.0
             for n, _ in functions]
    ordered = sorted(zip(costs, range(len(functions))))
    wanted = [_key(e[1]) for e in examples]
    inputs = [e[0] for e in examples]
    seen = {_key(inputs)}
    heap: list = [(0.0, 0, [], inputs)]
    deadline, counter = time.monotonic() + budget, 0
    while heap and time.monotonic() < deadline:
        cost, _, chain, values = heapq.heappop(heap)
        for extra, i in ordered:
            name, fn = functions[i]
            try:
                out = [fn(copy.deepcopy(v)) for v in values]
                signature = _key(out)
            except Exception:
                continue
            if signature in seen:
                continue
            seen.add(signature)
            if [_key(v) for v in out] == wanted:
                return chain + [name]
            if len(chain) + 1 < depth and len(heap) < 100_000:
                counter += 1
                heapq.heappush(heap, (cost + extra, counter, chain + [name], out))
    return None
