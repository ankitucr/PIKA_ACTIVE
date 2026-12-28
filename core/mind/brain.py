"""The cognitive loop.

perceive a goal -> recall a skill -> decide -> synthesize -> (learn more and
retry) -> wait for the owner's approval -> execute -> learn from the outcome.
Approved skills become building blocks for later skills, so ability compounds.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .dream import Guide, guided_search
from .library import learn_library
from .operators import expand
from .planner import plan
from .primitives import harvest, innate
from .synthesizer import build_tool, check_examples, run_tool, synthesize

ROOT = Path(__file__).resolve().parents[2]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def reliability(skill: dict) -> float:
    """Beta(1,1) estimate, so an unused skill starts at 0.5."""
    return (skill["successes"] + 1) / (skill["successes"] + skill["failures"] + 2)


class Mind:
    def __init__(self, root: str | Path = ROOT, *, sandbox: Any = None,
                 learner: Callable[[str], Any] | None = None) -> None:
        self.root = Path(root)
        self.path = self.root / "data" / "pika_mind.json"
        self.corpus = self.root / "data" / "github_code_corpus"
        self.sandbox = sandbox
        self.learner = learner

    # memory ------------------------------------------------------------
    def load(self) -> dict:
        if not self.path.is_file():
            return {"skills": {}, "proposals": {}, "goals": {}, "episodes": []}
        # A corrupt memory must stop loudly, never be silently overwritten.
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, state: dict) -> None:
        state["episodes"] = state["episodes"][-500:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    def _note(self, state: dict, event: str, **data: Any) -> None:
        state["episodes"].append({"at": _now(), "event": event, **data})

    # knowledge ---------------------------------------------------------
    def _primitives(self, state: dict, description: str) -> list[dict]:
        skills = [
            {"name": "run", "source": s["source"], "trusted": s["trusted"],
             "origin": f"skill:{s['name']}"}
            for s in sorted(state["skills"].values(), key=reliability, reverse=True)
            if reliability(s) >= 0.4
        ]
        words = set(re.findall(r"[a-z]{3,}", description.lower()))
        return skills + learn_library(state["skills"]) + innate() + harvest(self.corpus, words)

    # decide and create -------------------------------------------------
    def solve(self, name: str, description: str, examples: list, *, learn: bool = False) -> dict:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name):
            raise ValueError("Skill name must be lowercase letters, digits and underscore.")
        check_examples(examples)
        state = self.load()
        if name in state["skills"]:
            return {"decision": "ALREADY_KNOWN", "skill": name}

        for skill in sorted(state["skills"].values(), key=reliability, reverse=True):
            if all(self._matches(skill, given, want) for given, want in examples):
                self._note(state, "recalled", goal=name, skill=skill["name"])
                self._save(state)
                return {"decision": "REUSE_EXISTING", "skill": skill["name"]}

        steps = synthesize(examples, self._primitives(state, f"{name} {description}"),
                           sandbox=self.sandbox)
        learned = None
        if steps is None and learn and self.learner is not None:
            learned = self.learner(description or name.replace("_", " "))
            steps = synthesize(examples, self._primitives(state, f"{name} {description}"),
                               sandbox=self.sandbox)

        if steps is None:
            steps = self._intuition(state, f"{name} {description}", examples)
        if steps is None:
            steps = plan(examples, lambda sub: synthesize(
                sub, self._primitives(state, f"{name} {description}"),
                sandbox=self.sandbox, budget=10.0))

        goal = {"name": name, "description": description, "examples": examples, "updated_at": _now()}
        if steps is None:
            state["goals"][name] = goal
            self._note(state, "unsolved", goal=name)
            self._save(state)
            return {"decision": "UNSOLVED_WILL_RETRY", "goal": name, "learned": bool(learned)}

        source = build_tool(steps)
        proposal_id = uuid.uuid4().hex[:8]
        state["proposals"][proposal_id] = {
            **goal, "source": source, "sha256": _sha(source),
            "trusted": all(s["trusted"] for s in steps),
            "parts": [{k: s[k] for k in ("name", "source", "origin", "trusted")} for s in steps],
            "steps": [f"{s['name']} ({s['origin']})" for s in steps],
        }
        state["goals"].pop(name, None)
        self._note(state, "proposed", goal=name, proposal=proposal_id)
        self._save(state)
        return {"decision": "WAITING_FOR_APPROVAL", "proposal_id": proposal_id,
                "steps": state["proposals"][proposal_id]["steps"]}

    def _intuition(self, state: dict, text: str, examples: list) -> list | None:
        """Search deeper (4 steps), most probable programs first, if PIKA has dreamed."""
        guide = Guide.load(self.root / "data" / "pika_guide.npz")
        if guide is None:
            return None
        blocks = expand(self._primitives(state, text), examples)
        names = guided_search(examples, blocks, guide)
        if names is None:
            return None
        by_name = {b["name"]: b for b in reversed(blocks) if b["trusted"]}
        return [by_name[n] for n in names]

    def _matches(self, skill: dict, given: Any, want: Any) -> bool:
        ok, got = run_tool(skill["source"], given, trusted=skill["trusted"], sandbox=self.sandbox)
        return ok and got == want

    # owner gate --------------------------------------------------------
    def approve(self, proposal_id: str, *, confirm: Callable[[str], str]) -> dict:
        state = self.load()
        proposal = state["proposals"].get(proposal_id)
        if proposal is None:
            return {"success": False, "error": "unknown_proposal"}
        if _sha(proposal["source"]) != proposal["sha256"]:
            return {"success": False, "error": "proposal_source_changed"}
        answer = confirm(
            f"{proposal['source']}\nExamples: {json.dumps(proposal['examples'])}\n"
            f"Approve karne ke liye '{proposal_id}' type karein: "
        )
        if answer.strip() != proposal_id:
            return {"success": False, "error": "not_approved"}
        state = self.load()
        state["skills"][proposal["name"]] = {
            **state["proposals"].pop(proposal_id), "approved_at": _now(),
            "successes": 0, "failures": 0,
        }
        self._note(state, "approved", skill=proposal["name"])
        self._save(state)
        return {"success": True, "skill": proposal["name"]}

    def reject(self, proposal_id: str) -> dict:
        state = self.load()
        proposal = state["proposals"].pop(proposal_id, None)
        if proposal is None:
            return {"success": False, "error": "unknown_proposal"}
        self._note(state, "rejected", goal=proposal["name"])
        self._save(state)
        return {"success": True}

    # act and learn from the outcome ------------------------------------
    def use(self, name: str, value: Any) -> dict:
        state = self.load()
        skill = state["skills"].get(name)
        if skill is None or _sha(skill["source"]) != skill["sha256"]:
            return {"success": False, "error": "unknown_or_tampered_skill"}
        ok, output = run_tool(skill["source"], value, trusted=skill["trusted"], sandbox=self.sandbox)
        if not ok:
            skill["failures"] += 1
        self._note(state, "used", skill=name, ok=ok)
        self._save(state)
        return {"success": ok, "output": output, "reliability": round(reliability(skill), 3)}

    def feedback(self, name: str, correct: bool) -> dict:
        state = self.load()
        skill = state["skills"].get(name)
        if skill is None:
            return {"success": False, "error": "unknown_skill"}
        skill["successes" if correct else "failures"] += 1
        self._note(state, "feedback", skill=name, correct=correct)
        self._save(state)
        return {"success": True, "reliability": round(reliability(skill), 3)}

    # grow --------------------------------------------------------------
    def grow(self, *, learn: bool = True) -> list[dict]:
        """Retry unsolved goals with everything learned since they failed."""
        results = []
        for goal in list(self.load()["goals"].values()):
            results.append(self.solve(goal["name"], goal["description"], goal["examples"], learn=learn))
        return results

    def status(self) -> dict:
        state = self.load()
        return {
            "skills": {n: round(reliability(s), 3) for n, s in state["skills"].items()},
            "waiting_for_approval": {i: p["name"] for i, p in state["proposals"].items()},
            "unsolved_goals": list(state["goals"]),
            "recent": state["episodes"][-10:],
        }
