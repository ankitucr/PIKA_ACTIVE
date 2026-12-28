from core.mind.brain import Mind
from core.mind.growth import experience, weak_spots
from core.mind.library import learn_library
from core.mind.planner import split_goal


class NoDocker:
    def inspect(self):
        return {"available": False, "stage": "docker_cli_missing"}


yes = lambda prompt: prompt.rsplit("'", 2)[1]


def approve(brain, name, examples):
    result = brain.solve(name, "", examples)
    assert result["decision"] == "WAITING_FOR_APPROVAL", result
    assert brain.approve(result["proposal_id"], confirm=yes)["success"]


def test_planner_splits_and_recombines(tmp_path):
    brain = Mind(tmp_path, sandbox=NoDocker())
    examples = [[[1, 3, 2], {"sum": 6, "max": 3}], [[5, 5], {"sum": 10, "max": 5}],
                [[1, 9], {"sum": 10, "max": 9}]]
    approve(brain, "summary", examples)
    assert brain.use("summary", [4, 7])["output"] == {"sum": 11, "max": 7}
    assert split_goal([[1, 2], [2, 3], [3, 4]]) is None


def test_library_and_experience_come_from_approved_skills(tmp_path):
    brain = Mind(tmp_path, sandbox=NoDocker())
    approve(brain, "snake", [["Hello World", "hello_world"], ["A B C", "a_b_c"], ["Pi Ka", "pi_ka"]])
    skills = brain.load()["skills"]
    assert learn_library(skills) == []
    skills["copy"] = skills["snake"]
    blocks = learn_library(skills)
    assert blocks and all(b["trusted"] for b in blocks)
    compile(blocks[0]["source"], "lib", "exec")
    assert len(experience(skills)) == 2


def test_curiosity_weights_failed_blocks():
    impossible = ([[1, 991], [2, 17], [3, 5003]], ["double"])
    assert weak_spots(None, [impossible], budget=0.2) == {"double": 3.0}
