"""Command line for PIKA's mind: python -m core.mind <command>."""
from __future__ import annotations

import argparse
import json
import sys
import time

from .apply import apply_candidate
from .brain import ROOT, Mind


def _learn(topic: str):
    from core.platform_learning import PlatformLearner
    return PlatformLearner(ROOT).run_cycle(topic)["success"]


def _ask(prompt: str) -> str:
    # Approval must come from a person at a terminal, not from a pipe or script.
    if not sys.stdin.isatty():
        print("Approval ke liye interactive terminal chahiye.")
        return ""
    return input(prompt)


def run(argv: list[str], *, confirm=_ask, root=ROOT) -> dict | list:
    parser = argparse.ArgumentParser(prog="mind")
    sub = parser.add_subparsers(dest="command", required=True)
    solve = sub.add_parser("solve", help="Ask for a new tool from examples.")
    solve.add_argument("name")
    solve.add_argument("examples", help='JSON file or text: [[input, output], ...]')
    solve.add_argument("--description", default="")
    solve.add_argument("--learn", action="store_true", help="Learn from platforms if stuck.")
    for name in ("approve", "reject", "apply"):
        sub.add_parser(name).add_argument("id")
    use = sub.add_parser("use")
    use.add_argument("name")
    use.add_argument("input", help="JSON value")
    feedback = sub.add_parser("feedback")
    feedback.add_argument("name")
    feedback.add_argument("verdict", choices=("sahi", "galat"))
    grow = sub.add_parser("grow", help="Retry unsolved goals.")
    grow.add_argument("--every-hours", type=float, default=0)
    dream = sub.add_parser("dream", help="Train PIKA's own neural intuition (CPU).")
    dream.add_argument("--samples", type=int, default=60_000)
    sub.add_parser("status")
    sub.add_parser("daily", help="Learn, train, verify improvement and report.")
    args = parser.parse_args(argv)
    mind = Mind(root, learner=_learn)

    if args.command == "dream":
        from .dream import train
        guide = train(max(1000, args.samples))
        guide.save(mind.root / "data" / "pika_guide.npz")
        return {"success": True, "blocks_known": len(guide.names), "samples": args.samples}
    if args.command == "daily":
        from .daily import run_daily
        return run_daily(mind.root, learner=_learn)
    if args.command == "solve":
        text = args.examples
        if not text.lstrip().startswith("["):
            with open(text, encoding="utf-8-sig") as handle:
                text = handle.read()
        return mind.solve(args.name, args.description, json.loads(text), learn=args.learn)
    if args.command == "approve":
        return mind.approve(args.id, confirm=confirm)
    if args.command == "reject":
        return mind.reject(args.id)
    if args.command == "apply":
        return apply_candidate(root, args.id, confirm=confirm)
    if args.command == "use":
        return mind.use(args.name, json.loads(args.input))
    if args.command == "feedback":
        return mind.feedback(args.name, args.verdict == "sahi")
    if args.command == "grow":
        while args.every_hours > 0:
            print(json.dumps(mind.grow()), flush=True)
            time.sleep(max(0.25, args.every_hours) * 3600)
        return mind.grow()
    return mind.status()


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1:]), indent=2, ensure_ascii=False))
