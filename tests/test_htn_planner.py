from core.cognition.htn_planner import HTNPlanner, HTNMethod, HTNTask


class Weights:
    def get_weight(self, cohort, strategy):
        return {"engineering": 0.5, "test_driven": 1.8}.get(strategy, 1.0)


def test_multilevel_decomposition_and_dependency_order():
    planner = HTNPlanner()
    plan = planner.decompose({"name": "implement"}, {})
    assert plan["success"]
    positions = {step: i for i, step in enumerate(plan["execution_order"])}
    for step, deps in plan["dependencies"].items():
        assert all(positions[d] < positions[step] for d in deps)


def test_strategy_weights_choose_alternative():
    planner = HTNPlanner(strategy_weight_manager=Weights())
    plan = planner.decompose({"name": "implement"}, {"task_cohort": "engineering"})
    assert plan["method_id"] == "spec-test-iterate"


def test_replan_preserves_completed_steps_and_uses_fallback():
    planner = HTNPlanner()
    plan = planner.decompose({"name": "build"}, {})
    plan["completed_steps"] = ["inspect"]
    replacement = planner.replan(plan, "design", "design step failed", {})
    assert replacement["success"]
    assert replacement["preserved_completed_steps"] == ["inspect"]
    assert replacement["failed_steps"][-1]["reason"] == "design step failed"


def test_dependency_cycle_rejected():
    planner = HTNPlanner()
    cyclic = HTNMethod("cycle", "cycle", (
        HTNTask("a", "A", dependencies=("b",)),
        HTNTask("b", "B", dependencies=("a",)),
    ))
    planner.register_method(cyclic)
    try:
        planner.decompose({"name": "cycle"}, {})
    except ValueError as exc:
        assert "cycle" in str(exc)
    else:
        raise AssertionError("cycle should be rejected")
