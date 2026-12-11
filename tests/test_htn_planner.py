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
        if step not in positions:
            continue
        assert all(dep not in positions or positions[dep] < positions[step] for dep in deps)


def test_strategy_weights_choose_alternative():
    planner = HTNPlanner(strategy_weight_manager=Weights())
    plan = planner.decompose({"name": "implement"}, {"task_cohort": "engineering"})
    assert plan["method_id"] == "spec-test-iterate"


def _nested_planner():
    planner = HTNPlanner()
    planner.register_method(HTNMethod(
        "release-flow", "release", (
            HTNTask("prepare", "Prepare release workspace"),
            HTNTask("build-unit", "Build application", compound=True,
                    goal="build_unit", dependencies=("prepare",)),
            HTNTask("publish", "Publish verified artifact",
                    dependencies=("build-unit",)),
        ), "release",
    ))
    planner.register_method(HTNMethod(
        "01-build-primary", "build_unit", (
            HTNTask("fetch", "Fetch source"),
            HTNTask("compile", "Compile source", dependencies=("fetch",)),
        ), "primary",
    ))
    planner.register_method(HTNMethod(
        "02-build-fallback", "build_unit", (
            HTNTask("fetch", "Fetch source"),
            HTNTask("compile-alt", "Compile with fallback toolchain",
                    dependencies=("fetch",)),
        ), "fallback",
    ))
    return planner


def test_nested_compound_tasks_expand_to_dependency_ordered_primitives():
    planner = _nested_planner()
    plan = planner.decompose({"name": "release"}, {})
    assert plan["success"] is True
    assert plan["tree"]["kind"] == "compound"
    assert plan["tree"]["children"][1]["kind"] == "compound"
    nodes = {node["id"]: node for node in plan["nodes"]}
    assert nodes["build-unit"]["kind"] == "compound"
    assert nodes["build-unit/fetch"]["kind"] == "primitive"
    assert nodes["build-unit/compile"]["dependencies"] == ["build-unit/fetch"]
    assert "prepare" in nodes["build-unit/fetch"]["dependencies"]
    assert set(nodes["publish"]["dependencies"]) == {
        "build-unit/fetch", "build-unit/compile"
    }
    positions = {step: index for index, step in enumerate(plan["execution_order"])}
    assert positions["prepare"] < positions["build-unit/fetch"]
    assert positions["build-unit/fetch"] < positions["build-unit/compile"]
    assert positions["build-unit/compile"] < positions["publish"]


def test_replan_after_completed_prerequisites_uses_alternate_nested_method():
    planner = _nested_planner()
    plan = planner.decompose({"name": "release"}, {"attempt_id": "release-try-1"})
    for node in plan["nodes"]:
        if node["id"] in {"prepare", "build-unit/fetch"}:
            node["status"] = "completed"
    plan["completed_steps"] = ["prepare", "build-unit/fetch"]

    replacement = planner.replan(
        plan, "build-unit/compile", "primary compiler failed", {}
    )
    assert replacement["success"] is True
    assert replacement["selected_methods"]["build-unit"] == "02-build-fallback"
    assert replacement["preserved_completed_steps"] == [
        "build-unit/fetch", "prepare"
    ]
    replacement_nodes = {node["id"]: node for node in replacement["nodes"]}
    assert replacement_nodes["prepare"]["status"] == "completed"
    assert replacement_nodes["build-unit/fetch"]["status"] == "completed"
    assert "prepare" not in replacement["execution_order"]
    assert "build-unit/fetch" not in replacement["execution_order"]
    assert "build-unit/compile-alt" in replacement["execution_order"]
    assert replacement["penalized_method"] == {
        "goal": "build_unit", "method_id": "01-build-primary"
    }

    # The failed alternative is penalized only for this attempt. If the
    # fallback also fails, the planner must fail closed rather than loop.
    second = planner.replan(
        replacement, "build-unit/compile-alt", "fallback compiler failed", {}
    )
    assert second["success"] is False
    assert second["error"] == "NO_VIABLE_FALLBACK"
    assert second["detail"] == "NO_VIABLE_FALLBACK"
    assert second["preserved_completed_steps"] == [
        "build-unit/fetch", "prepare"
    ]


def test_replan_preserves_completed_steps_for_legacy_flat_method():
    planner = HTNPlanner()
    plan = planner.decompose({"name": "build"}, {})
    plan["completed_steps"] = ["inspect"]
    replacement = planner.replan(plan, "design", "design step failed", {})
    assert replacement["success"]
    assert replacement["preserved_completed_steps"] == ["inspect"]
    assert replacement["failed_steps"][-1]["reason"] == "design step failed"


def test_dependency_cycle_is_rejected_cleanly():
    planner = HTNPlanner()
    planner.register_method(HTNMethod("cycle", "cycle", (
        HTNTask("a", "A", dependencies=("b",)),
        HTNTask("b", "B", dependencies=("a",)),
    )))
    plan = planner.decompose({"name": "cycle"}, {})
    assert plan["success"] is False
    assert plan["error"] == "INVALID_METHOD_DAG"
    assert "cycle" in plan["detail"]


def test_recursive_compound_cycle_is_protected():
    planner = HTNPlanner()
    planner.register_method(HTNMethod("parent-method", "parent", (
        HTNTask("child", "Child", compound=True, goal="child"),
    )))
    planner.register_method(HTNMethod("child-method", "child", (
        HTNTask("parent-again", "Parent again", compound=True, goal="parent"),
    )))
    plan = planner.decompose({"name": "parent"}, {})
    assert plan["success"] is False
    assert plan["error"] == "HTN_RECURSIVE_CYCLE"
    assert plan["cycle"] == ["parent", "child", "parent"]


def test_htn_constructor_and_legacy_planner_constructor_compatibility():
    from core.planner import Planner
    assert HTNPlanner().strategy_weight_manager is None
    assert HTNPlanner().concept_graph is None
    legacy = Planner()
    assert legacy.htn_planner is None
    assert legacy.plan("analyse a task")["goal"] == "analyse a task"
    assert Planner(htn_planner=HTNPlanner()).plan("build an API")["htn_plan"]["success"]

def test_legacy_task_analyzer_constructor_and_subclass_without_super():
    from core.task_analyzer import TaskAnalyzer

    analyzer = TaskAnalyzer()
    result = analyzer.analyze("implement a small deterministic parser")
    assert "intent_graph" in result
    assert "implement" in result["intent_graph"]["action_verbs"]
    assert isinstance(result["intent_graph"]["target_entities"], list)

    class LegacyAnalyzer(TaskAnalyzer):
        def __init__(self):
            pass

    legacy = LegacyAnalyzer()
    assert legacy.analyze("inspect the repository")["intent_graph"]["target_entities"] == []


def test_legacy_planner_subclass_without_super_keeps_plan_contract():
    from core.planner import Planner

    class LegacyPlanner(Planner):
        def __init__(self):
            pass

    result = LegacyPlanner().plan("inspect the repository")
    assert result["goal"] == "inspect the repository"
    assert "subtasks" in result and "execution_order" in result

def test_all_phase63_components_keep_optional_legacy_defaults():
    import inspect
    from core.live_runtime import PIKALiveRuntime
    from core.memory.concept_graph import AssociativeConceptGraph
    from core.native_knowledge_extractor import NativeEngineeringKnowledgeExtractor

    graph = AssociativeConceptGraph()
    assert graph.items == {}
    assert graph.edges == {}
    assert graph.version_registry is None
    assert NativeEngineeringKnowledgeExtractor().parser_registry is not None
    assert inspect.signature(PIKALiveRuntime).parameters["root"].default is None
