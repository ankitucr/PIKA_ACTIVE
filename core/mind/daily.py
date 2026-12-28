"""PIKA's daily routine: learn, dream, verify improvement, retry, report.

A newly trained network replaces the current one only if it solves at least as
many selection tasks. Progress is reported on a second, separate task set that
is never used for selection.
"""
from __future__ import annotations

import json
import os
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .brain import Mind, reliability
from .library import learn_library
from .dream import Guide, _loaded, dream, guided_search, train
from .growth import experience, weak_spots
from .operators import expand
from .primitives import innate

SELECT_SEED, REPORT_SEED, PRACTICE_SEED = 1111, 2222, 3333
DEFAULT_TOPICS = ["program synthesis", "agent memory", "task planner python",
                  "text processing utilities", "decision engine"]


def known_tasks(seed: int, count: int) -> list[tuple[list, list[str]]]:
    """The same seed always gives the same tasks, with the program that made them."""
    rng = random.Random(seed)
    blocks = _loaded(expand(innate(), [[[2, ",", " "], "."]] * 3))
    tasks: list[tuple[list, list[str]]] = []
    while len(tasks) < count:
        task = dream(rng, blocks, rng.choice((3, 4)))
        if task:
            tasks.append(task)
    return tasks


def benchmark_tasks(seed: int, count: int) -> list[list]:
    return [examples for examples, _ in known_tasks(seed, count)]


def score(guide: Guide | None, tasks: list[list], budget: float) -> int:
    return sum(
        guided_search(ex, expand(innate(), ex), guide, depth=4, budget=budget) is not None
        for ex in tasks
    )


def _topic(root: Path, day: int) -> str:
    path = root / "data" / "pika_topics.txt"
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    topics = [line.strip() for line in lines if line.strip()] or DEFAULT_TOPICS
    return topics[day % len(topics)]


def run_daily(root: str | Path, *, learner: Callable[[str], Any] | None = None,
              samples: int = 60_000, tasks: int = 30, budget: float = 4.0,
              epochs: int = 30) -> dict[str, Any]:
    root = Path(root)
    data = root / "data"
    journal = data / "pika_daily.jsonl"
    history = journal.read_text(encoding="utf-8").splitlines() if journal.is_file() else []
    previous = json.loads(history[-1]) if history else None
    day = len(history)
    report: dict[str, Any] = {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"), "day": day + 1,
    }

    report["topic"] = _topic(root, day)
    try:
        report["learned"] = bool(learner(report["topic"])) if learner else False
    except Exception as exc:  # no internet must not stop the rest of the day
        report["learned"] = False
        report["learn_error"] = f"{type(exc).__name__}: {exc}"[:300]

    model = data / "pika_guide.npz"
    selection = benchmark_tasks(SELECT_SEED, tasks)
    current = Guide.load(model)
    mind = Mind(root)
    skills = mind.load()["skills"]
    focus = weak_spots(current, known_tasks(PRACTICE_SEED + day, tasks), budget=budget) if current else {}
    report["weak_blocks"] = sorted(focus, key=focus.get, reverse=True)[:8]
    # Off by default: in testing, focusing dreams on weak blocks lowered the score.
    if os.getenv("PIKA_CURIOSITY") != "1":
        focus = None
    report["experience_tasks"] = len(experience(skills))
    candidate = train(samples, epochs=epochs, seed=day,
                      experience=experience(skills), focus=focus)
    old_score = score(current, selection, budget)
    new_score = score(candidate, selection, budget)
    report["new_network_accepted"] = current is None or new_score >= old_score
    report["selection"] = {"current": old_score, "candidate": new_score, "of": tasks}
    if report["new_network_accepted"]:
        temp = data / "pika_guide.tmp.npz"
        candidate.save(temp)
        os.replace(temp, model)

    report["score"] = score(Guide.load(model), benchmark_tasks(REPORT_SEED, tasks), budget)
    report["of"] = tasks
    report["change_since_last"] = (
        report["score"] - previous["score"] if previous and previous.get("of") == tasks else None
    )

    report["retried"] = [r["decision"] for r in mind.grow(learn=False)]
    state = mind.load()
    report["skills"] = {n: round(reliability(s), 3) for n, s in state["skills"].items()}
    report["library_blocks"] = len(learn_library(state["skills"]))
    report["waiting_for_approval"] = {i: p["name"] for i, p in state["proposals"].items()}
    report["unsolved_goals"] = list(state["goals"])

    data.mkdir(parents=True, exist_ok=True)
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report
