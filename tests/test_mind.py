from pathlib import Path

import pytest

from core.mind.brain import Mind
from core.mind.primitives import harvest
from core.mind.synthesizer import synthesize


class NoDocker:
    def inspect(self):
        return {"available": False, "stage": "docker_cli_missing"}


SNAKE = [["Hello World", "hello_world"], ["A B C", "a_b_c"], ["Pika Brain", "pika_brain"]]
yes = lambda prompt: prompt.rsplit("'", 2)[1]


def mind(tmp_path: Path) -> Mind:
    return Mind(tmp_path, sandbox=NoDocker())


def test_synthesizes_waits_for_approval_then_runs(tmp_path):
    brain = mind(tmp_path)
    result = brain.solve("snake_case", "make snake case", SNAKE)
    assert result["decision"] == "WAITING_FOR_APPROVAL"
    assert not brain.use("snake_case", "X Y")["success"]

    assert not brain.approve(result["proposal_id"], confirm=lambda _: "yes")["success"]
    assert brain.approve(result["proposal_id"], confirm=yes)["success"]
    assert brain.use("snake_case", "New Tool Here")["output"] == "new_tool_here"


def test_recalls_and_learns_from_feedback(tmp_path):
    brain = mind(tmp_path)
    brain.approve(brain.solve("snake_case", "", SNAKE)["proposal_id"], confirm=yes)
    assert brain.solve("underscore_name", "", SNAKE) == {"decision": "REUSE_EXISTING", "skill": "snake_case"}
    assert brain.feedback("snake_case", False)["reliability"] < 0.5


def test_approved_skill_becomes_a_building_block(tmp_path):
    brain = mind(tmp_path)
    brain.approve(brain.solve("snake_case", "", SNAKE)["proposal_id"], confirm=yes)
    result = brain.solve("loud_snake", "", [["a b", "A_B"], ["c d", "C_D"], ["e f g", "E_F_G"]])
    assert result["decision"] == "WAITING_FOR_APPROVAL"


def test_unsolved_goal_is_kept_and_retried_after_learning(tmp_path):
    brain = mind(tmp_path)
    examples = [[1, 41], [2, 977], [7, 3]]
    assert brain.solve("random_map", "", examples)["decision"] == "UNSOLVED_WILL_RETRY"
    assert brain.status()["unsolved_goals"] == ["random_map"]
    assert brain.grow(learn=False)[0]["decision"] == "UNSOLVED_WILL_RETRY"


def test_harvest_skips_unsafe_code_and_never_runs_it_on_host(tmp_path):
    corpus = tmp_path / "data/github_code_corpus/a/b"
    corpus.mkdir(parents=True)
    (corpus / "m.py").write_text(
        "def ten_times(n):\n    return n * 10\n\n"
        "def bad(n):\n    return open(n).read()\n\n"
        "def worse(n):\n    return n.__class__\n"
    )
    found = harvest(tmp_path / "data/github_code_corpus", set())
    assert [f["name"] for f in found] == ["ten_times"] and not found[0]["trusted"]
    steps = synthesize([[1, 10], [2, 20], [7, 70]], found, sandbox=NoDocker())
    assert steps and all(s["trusted"] for s in steps)


@pytest.mark.parametrize("examples,unseen,expected", [
    ([[[2, 3], 6], [[4, 5], 20], [[7, 6], 42]], [9, 9], 81),
    ([[[1, 2, 3], [10, 20, 30]], [[4], [40]], [[5, 0], [50, 0]]], [7, 8], [70, 80]),
    ([[[1, 9, 12], [9, 12]], [[30, 2], [30]], [[5, 6, 7], [6, 7]]], [100, 1], [100]),
    ([[4, 2], [7, 14], [10, 5], [3, 6], [8, 4], [5, 10]], 12, 6),
])
def test_two_inputs_map_filter_and_if(tmp_path, examples, unseen, expected):
    brain = mind(tmp_path)
    result = brain.solve("tool", "", examples)
    assert result["decision"] == "WAITING_FOR_APPROVAL", result
    brain.approve(result["proposal_id"], confirm=yes)
    assert brain.use("tool", unseen)["output"] == expected


def test_every_block_compiles():
    from core.mind.operators import expand
    from core.mind.primitives import innate

    for item in expand(innate(), [[["a", 2], "a"]] * 3):
        compile(item["source"], item["name"], "exec")


def test_own_network_trains_saves_and_guides(tmp_path):
    from core.mind.dream import Guide, train

    guide = train(1500, epochs=3)
    guide.save(tmp_path / "data/pika_guide.npz")
    loaded = Guide.load(tmp_path / "data/pika_guide.npz")
    assert loaded.probabilities(SNAKE) == pytest.approx(guide.probabilities(SNAKE))
    result = mind(tmp_path).solve("snake_case", "", SNAKE)
    assert result["decision"] == "WAITING_FOR_APPROVAL"


def test_needs_three_examples(tmp_path):
    with pytest.raises(ValueError):
        mind(tmp_path).solve("x_tool", "", [[1, 1]])
