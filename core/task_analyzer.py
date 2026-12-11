import re
from typing import Any


class TaskAnalyzer:
    """
    Phase 27 task intelligence.

    Classifies the user's intent before selecting tools or workers.

    Priority:
        1. Coding / implementation
        2. Debugging
        3. Explicit deterministic calculation
        4. Text analysis
        5. Planning
        6. General analysis / reasoning
    """

    def __init__(self, concept_graph: Any = None) -> None:
        self.concept_graph = concept_graph

    def analyze(
        self,
        task: str,
        memories: dict[str, Any] | None = None,
        concept_graph: Any = None,
    ) -> dict[str, Any]:

        text = task.lower().strip()

        capabilities: list[str] = []
        tool_capabilities: list[str] = []

        # ---------------------------------------------------------
        # INTENT SIGNALS
        # ---------------------------------------------------------

        coding_markers = [
            "write a function",
            "create a function",
            "define a function",
            "implement a function",
            "write code",
            "create code",
            "generate code",
            "python code",
            "javascript code",
            "typescript code",
            "class ",
            "def ",
            "function ",
            "implement ",
            "program ",
            "script ",
            "api ",
            "debug ",
            "refactor ",
        ]

        coding_intent = any(
            marker in text
            for marker in coding_markers
        )

        debugging_markers = [
            "debug",
            "error",
            "exception",
            "traceback",
            "fix",
            "broken",
            "not working",
            "fails",
            "failure",
            "bug",
        ]

        debugging_intent = any(
            marker in text
            for marker in debugging_markers
        )

        # ---------------------------------------------------------
        # CODING
        #
        # Coding takes precedence over calculation words such as
        # "multiply", "sum", "add", etc.
        # ---------------------------------------------------------

        if coding_intent:
            capabilities.append("coding")

        # ---------------------------------------------------------
        # DEBUGGING
        # ---------------------------------------------------------

        if debugging_intent:
            capabilities.append("debugging")

        # ---------------------------------------------------------
        # EXPLICIT DETERMINISTIC CALCULATION
        #
        # Only classify as a tool calculation when the user's
        # primary intent is actually to calculate a value.
        # ---------------------------------------------------------

        calculation_markers = [
            "calculate",
            "calculation",
            "what is the sum",
            "what is the product",
            "what is the difference",
            "what is the result",
            "add ",
            "subtract ",
            "divide ",
            "multiply ",
        ]

        calculation_intent = any(
            marker in text
            for marker in calculation_markers
        )

        # A coding request containing words such as "multiply"
        # should NOT become a deterministic calculation task.
        if calculation_intent and not coding_intent:
            capabilities.append("calculation")
            tool_capabilities.append("calculation")

        # ---------------------------------------------------------
        # TEXT
        # ---------------------------------------------------------

        text_markers = [
            "length of this text",
            "character count",
            "count characters",
            "text length",
        ]

        if any(
            marker in text
            for marker in text_markers
        ):
            capabilities.append("text")
            tool_capabilities.append("text")

        # ---------------------------------------------------------
        # ANALYSIS
        # ---------------------------------------------------------

        analysis_markers = [
            "analyze",
            "analysis",
            "compare",
            "explain",
            "evaluate",
            "inspect",
            "review",
            "why",
        ]

        if any(
            marker in text
            for marker in analysis_markers
        ):
            capabilities.append("analysis")

        # ---------------------------------------------------------
        # PLANNING
        # ---------------------------------------------------------

        planning_markers = [
            "plan",
            "planning",
            "architecture",
            "design",
            "roadmap",
            "strategy",
        ]

        if any(
            marker in text
            for marker in planning_markers
        ):
            capabilities.append("planning")

        # ---------------------------------------------------------
        # GENERATION
        # ---------------------------------------------------------

        generation_markers = [
            "write",
            "create",
            "generate",
            "build",
            "make",
            "produce",
        ]

        if any(
            marker in text
            for marker in generation_markers
        ):
            capabilities.append("generation")

        # ---------------------------------------------------------
        # REASONING
        # ---------------------------------------------------------

        reasoning_markers = [
            "solve",
            "reason",
            "calculate",
            "logic",
            "figure out",
            "determine",
        ]
        native_fact_reasoning_markers = (
            "reason from facts",
            "infer from facts",
            "deduce from facts",
            "run native reasoning",
            "perform native inference",
            "reason over learned code",
            "reason over learned github code",
            "reason over acquired github source",
            "build a knowledge graph from learned code",
            "analyze the learned dependency graph",
            "explain code dependency path",
            "explain learned code relation",
            "show proof path in learned code",
            "trace learned code relation",
            "trace learned github dependency",
            "analyze code change impact",
            "find downstream dependents",
            "what depends on this module",
            "trace class consumers",
            "find consumers of this class",
            "analyze impact of changing",
            "discover tests for code change",
            "find tests for this code change",
            "find tests affected by this module",
            "build a test plan for code change",
            "plan tests for code impact",
            "select tests for changed module",
            "analyze change set impact",
            "analyze multi-file change impact",
            "trace impacts for changed modules",
            "analyze impact for changed files",
            "multi target code impact",
            "analyze combined code changes",
        )
        explicit_fact_reasoning = any(
            marker in text for marker in native_fact_reasoning_markers
        )
        self_evolution_markers = (
            "self-evolve",
            "stage native improvement",
            "propose deterministic improvement",
        )
        symbolic_reasoning_markers = (
            "bounded symbolic reasoning",
            "reason with declarative rules",
            "apply declarative rules",
            "evaluate supplied logical rules",
            "check contradictions in supplied facts",
            "reason over supplied facts and rules",
        )
        explicit_self_evolution = any(marker in text for marker in self_evolution_markers)
        explicit_symbolic_reasoning = any(marker in text for marker in symbolic_reasoning_markers)

        special_native_capability = None
        if explicit_fact_reasoning:
            special_native_capability = "native_fact_reasoning"
        elif explicit_self_evolution:
            special_native_capability = "native_self_evolution"
        elif explicit_symbolic_reasoning:
            special_native_capability = "native_symbolic_reasoning"

        if special_native_capability:
            capabilities.append(special_native_capability)
        elif any(marker in text for marker in reasoning_markers):
            capabilities.append("reasoning")

        # ---------------------------------------------------------
        # REMOVE DUPLICATES
        # ---------------------------------------------------------

        if special_native_capability:
            # Bounded native routes must not mix with workspace generation,
            # unrelated tools or a generic provider's reasoning capability.
            capabilities = [special_native_capability]
            tool_capabilities = []

        capabilities = list(
            dict.fromkeys(capabilities)
        )

        tool_capabilities = list(
            dict.fromkeys(tool_capabilities)
        )

        if not capabilities:
            capabilities.append("reasoning")

        # ---------------------------------------------------------
        # TASK TYPE
        #
        # Intent priority is important here.
        # ---------------------------------------------------------

        if coding_intent:
            task_type = "coding"

        elif debugging_intent:
            task_type = "debugging"

        elif "calculation" in capabilities:
            task_type = "calculation"

        elif "text" in capabilities:
            task_type = "text"

        elif "planning" in capabilities:
            task_type = "planning"

        elif "analysis" in capabilities:
            task_type = "analysis"

        elif "generation" in capabilities:
            task_type = "generation"

        else:
            task_type = "reasoning"

        # ---------------------------------------------------------
        # COMPLEXITY
        # ---------------------------------------------------------

        complexity = self._complexity(
            text,
            capabilities,
        )

        # ---------------------------------------------------------
        # TOOL DECISION
        # ---------------------------------------------------------

        tool_required = bool(
            tool_capabilities
        )

        strategy = self._strategy(
            task_type,
            complexity,
            tool_required,
        )

        graph = concept_graph or getattr(self, "concept_graph", None)
        verbs = list(dict.fromkeys(re.findall(
            r"(?<![A-Za-z0-9_])(implement|build|create|develop|fix|debug|inspect|analyze|analyse|compare|test|verify|deploy|plan|review|extract|integrate|update|remove|add)(?![A-Za-z0-9_])",
            text,
        )))
        entities = list(dict.fromkeys(re.findall(
            r"(?<![A-Za-z0-9_])(?:[A-Z][A-Za-z0-9_]*|[a-z_]+[.]py|[a-z_]+[.]json)(?![A-Za-z0-9_])", task
        )))[:30]
        constraints = [marker for marker in (
            "offline", "deterministic", "backward compatible", "no external",
            "read-only", "production", "windows", "linux", "docker",
        ) if marker in text]
        dependencies = []
        if "then" in text or "after" in text:
            dependencies.append({"type": "sequence", "source": "earlier_action", "target": "later_action"})
        associative = []
        if graph is not None:
            try:
                associative = graph.recall(task, top_k=5, max_hops=2)
            except (AttributeError, TypeError, ValueError):
                associative = []
        return {
            "task": task,
            "task_type": task_type,
            "capabilities": capabilities,
            "tool_capabilities": tool_capabilities,
            "tool_required": tool_required,
            "complexity": complexity,
            "strategy": strategy,
            "memory_available": bool(memories),
            "intent_graph": {
                "action_verbs": verbs,
                "target_entities": entities,
                "constraints": constraints,
                "dependencies": dependencies,
                "associative_concepts": associative,
            },
        }

    @staticmethod
    def _complexity(
        text: str,
        capabilities: list[str],
    ) -> str:

        score = 0

        if len(text) > 120:
            score += 1

        if len(text) > 300:
            score += 1

        complex_markers = [
            "architecture",
            "system",
            "multiple",
            "integrate",
            "refactor",
            "production",
            "security",
            "database",
            "distributed",
            "optimize",
        ]

        score += sum(
            1
            for marker in complex_markers
            if marker in text
        )

        if len(capabilities) >= 3:
            score += 1

        if score >= 4:
            return "high"

        if score >= 2:
            return "medium"

        return "low"

    @staticmethod
    def _strategy(
        task_type: str,
        complexity: str,
        tool_required: bool,
    ) -> str:

        if tool_required:
            return (
                "Use a registered deterministic tool when it "
                "directly satisfies the user's calculation or "
                "text operation."
            )

        if task_type == "debugging":
            return (
                "Inspect the failure, identify the root cause, "
                "produce a correction, then independently validate it."
            )

        if task_type == "coding":
            return (
                "Understand the requested behavior, implement "
                "the solution, then independently validate it."
            )

        if task_type == "planning":
            return (
                "Decompose the objective into ordered steps "
                "and identify required capabilities."
            )

        if task_type == "analysis":
            return (
                "Extract relevant evidence, analyze it, "
                "and produce a justified result."
            )

        return (
            "Break the task into logical steps and verify "
            "the resulting answer."
        )
