from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import sys
import uuid
from pathlib import Path
from typing import Any

from core.live_runtime import PIKALiveRuntime
from core.phase36.attestor_policy import load_attestor_trust_policy


def _dump(value: Any, *, limit: int = 12000) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    print(text if len(text) <= limit else text[:limit] + "\n... [truncated]")


def _show_result(result: dict[str, Any]) -> None:
    print("\n" + "=" * 68)
    print("PIKA TASK RESULT")
    print("=" * 68)
    print("STATUS:", "SUCCESS" if result.get("success") else "INCOMPLETE / FAILED")
    print("AGENT:", result.get("agent"))
    print("OUTPUT:")
    print(result.get("output") or "[No output]")
    evaluation = result.get("evaluation")
    if evaluation is not None:
        print("\nEVALUATION:")
        _dump(evaluation, limit=4000)
    attempts = result.get("attempts", [])
    print("\nATTEMPTS:", len(attempts) if isinstance(attempts, list) else "unknown")
    staged = result.get("staged_repair_candidates", [])
    if staged:
        print("\nSAFE REPAIR CANDIDATES STAGED (live source unchanged):")
        _dump(staged, limit=8000)
        print("Use /candidates to inspect. No candidate was executed or promoted.")
    repair_states = []
    if isinstance(attempts, list):
        for item in attempts:
            attempt_result = item.get("result", {}) if isinstance(item, dict) else {}
            repair = attempt_result.get("phase33_repair") if isinstance(attempt_result, dict) else None
            if isinstance(repair, dict):
                repair_states.append({"stage": repair.get("stage"), "success": repair.get("success"), "error": repair.get("error")})
    if repair_states:
        print("\nSELF-REPAIR GATE:")
        _dump(repair_states, limit=3000)
    print("=" * 68)


def _print_status(runtime: PIKALiveRuntime) -> None:
    data = runtime.status()
    print("\nPIKA LIVE STATUS")
    print("Identity:", data.get("identity"))
    print("Mission:", data.get("mission"))
    print("Inference backend:", data.get("provider", {}).get("name", "none"))
    print("External LLM/API calls: DISABLED")
    print("Memory:", data.get("memory"))
    print("Concept graph:", data.get("concept_graph"))
    print("Self-awareness:", data.get("self_awareness"))
    print("Capability map:", data.get("capability_map"))
    print("Uncertainty:", data.get("uncertainty"))
    print("Resource governor:", data.get("resource_governor"))
    print("Synthesis mode:", runtime.verified_patch_pipeline.synthesis_mode)
    print("External AI bypassed:", runtime.verified_patch_pipeline.external_ai_bypassed)
    print("Ledger valid:", data.get("ledger", {}).get("valid"))
    print("Python files inventoried:", data.get("python_file_count"))
    from core.native_cognition import NativeCognitionEngine
    print("Native learning:")
    _dump(NativeCognitionEngine(runtime.root).status(), limit=3000)
    print("Attestor trust:", data.get("attestor_trust"))
    print("Self-repair:", data.get("self_repair"))
    print("Safety:", data.get("safety"))
    print("Verified self-improvement:", data.get("verified_self_improvement"))
    print("Result-attested runner:", data.get("result_attested_runner"))
    print("Capability pipeline:", data.get("capability_pipeline"))


def _print_goals(runtime: PIKALiveRuntime) -> None:
    data = runtime.goals()
    print("\nPIKA GOAL QUEUE")
    for goal in data.get("goals", []):
        print(f"- [{goal.get('priority', '?')}] {goal.get('id')} ({goal.get('status')})")
        print("  ", goal.get("reason", ""))
    if not data.get("goals"):
        print(data.get("error", "No pending goals."))


def _print_candidates(runtime: PIKALiveRuntime) -> None:
    rows = runtime.list_candidates()
    if not rows:
        print("No repair candidates have been staged yet.")
        return
    print("\nSTAGED REPAIR CANDIDATES")
    for row in rows[:50]:
        print(f"- {row.get('candidate_id')} | {row.get('state')} | {row.get('file_count')} file(s)")


def _help() -> None:
    print("""
PIKA LIVE COMMANDS
  /help                          Show this help
  /status                        Brain, memory, ledger and safety status
  /pc                            Read-only PC body status (default)
  /pc status                     Read-only PC body status
  /pc workspace.list [--limit N] List the dedicated PC workspace
  /pc workspace.read <path>      Read a scoped workspace text file
  /pc workspace.create <path> <text>
                                 Create a new scoped workspace file
  /pc sandbox.tests --sources a.py,b.py --tests tests/test_x.py --acknowledge-untrusted-sandbox
                                 Run explicit tests locally; result remains UNVERIFIED_LOCAL
  /evolve                        Run observe -> reflect -> native TDD synthesis loop
  /sleep [--force]               Run resource-gated wake/sleep consolidation
  /approve <candidate_id>        Bind review to exact Phase 60 evidence hashes
  /dashboard                     Show persisted verified evolution and fitness history
  /attestor-verify               Verify the configured global attestor deployment
  /self-analyze                  Analyze PIKA source and build improvement queue
  /mind <command>                PIKA brain: solve, approve, use, feedback, grow, status, apply
  /learn <owner/repo>            Learn source structure from a GitHub repository
  /platform <topic|url> [--try N] Learn from all platforms or one repo URL; --try uses Docker
  /research <url-or-file>         Ingest public RFC, paper or technical document
  /research-claims [limit]        List persisted, unverified research claims
  /research-experiment <claim_id> Create a bounded experiment plan for a claim
  /research-execute <experiment_id>
                                 Execute only through existing experiment runners
  /knowledge <terms>             Search code knowledge and associative concepts
  /recall <query>                 Recall linked memories and concepts
  /plan <goal>                    Show the native HTN decomposition and fallbacks
  /goals                         Show current evidence-based goals
  /memory                        Show persistent memory counts
  /inspect                       Run read-only static architecture inspection
  /candidates                    List staged repair candidates
  /candidate <id>                Inspect candidate integrity and diff
  /bundles                       Verify and list staged capability bundles
  /bundle-stage <root> <name> --files a.py,b.py [--tests tests/x.py]
                                 Intake multiple Python files as untrusted data
  /diagnose <id> <tests/file.py> --i-understand-not-os-sandboxed
                                 Run a focused test in a temporary copy.
                                 WARNING: code runs as this Termux user; not an OS sandbox.
  /quit                          Exit PIKA Live

Enter any other text to send a task to PIKA Brain.
Capability intake is inert. Attested evaluation requires explicit trusted tests
and a pinned external host attestor. Automatic promotion additionally requires
a separately signed owner policy and external rollback storage.
""".strip())


async def _heartbeat(runtime: PIKALiveRuntime, stop: asyncio.Event,
                     busy: asyncio.Event, interval: int) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            break
        except asyncio.TimeoutError:
            if busy.is_set():
                print("\n[PIKA HEARTBEAT] Brain is busy; evolution cycle deferred.")
                continue
            try:
                wake = await asyncio.to_thread(runtime.run_wake_cycle)
                result = await asyncio.to_thread(runtime.evolve)
                goals = result.get("plan", {}).get("goals", [])
                improvement = result.get("verified_self_improvement", {})
                capability = result.get("capability_pipeline", {})
                print(
                    f"\n[PIKA HEARTBEAT] cycle complete | goals={len(goals)}"
                    f" | hypotheses={improvement.get('native_hypotheses', 0)}"
                    f" | bundles={capability.get('staged_bundle_count', 0)}"
                    f" | capability={capability.get('state', 'NOT_REPORTED')}"
                    f" | memory_stale={wake.get('memory_versions', {}).get('stale', 0)}"
                )
            except Exception as exc:
                print(f"\n[PIKA HEARTBEAT] cycle error: {type(exc).__name__}: {exc}")


async def _handle_command(runtime: PIKALiveRuntime, line: str) -> bool:
    try:
        parts = shlex.split(line)
    except ValueError as exc:
        print("Command parse error:", exc)
        return True
    command = parts[0].lower() if parts else ""

    if command in {"/quit", "/exit"}:
        return False
    if command == "/help":
        _help()
    elif command == "/status":
        _print_status(runtime)
    elif command == "/pc":
        action = parts[1] if len(parts) > 1 else "status"
        payload: dict[str, Any] = {}
        if action == "status":
            if len(parts) > 2:
                print("Usage: /pc [status]")
                return True
        elif action == "workspace.list":
            if len(parts) == 4 and parts[2] == "--limit":
                try:
                    payload["limit"] = int(parts[3])
                except ValueError:
                    print("Workspace list limit must be an integer.")
                    return True
            elif len(parts) != 2:
                print("Usage: /pc workspace.list [--limit N]")
                return True
        elif action == "workspace.read":
            if len(parts) != 3:
                print("Usage: /pc workspace.read <relative-path>")
                return True
            payload["path"] = parts[2]
        elif action == "workspace.create":
            if len(parts) != 4:
                print('Usage: /pc workspace.create <relative-path> "text content"')
                return True
            payload.update({"path": parts[2], "content": parts[3]})
        elif action == "sandbox.tests":
            options = {"--sources": "source_paths", "--tests": "test_paths"}
            index = 2
            acknowledged = False
            while index < len(parts):
                option = parts[index]
                if option == "--acknowledge-untrusted-sandbox":
                    acknowledged = True
                    index += 1
                    continue
                if option not in options and option != "--timeout":
                    print("Unsupported /pc sandbox.tests option; no command was run.")
                    return True
                if index + 1 >= len(parts):
                    print("Missing value for", option)
                    return True
                value = parts[index + 1]
                if option == "--timeout":
                    try:
                        payload["timeout"] = int(value)
                    except ValueError:
                        print("Timeout must be an integer.")
                        return True
                else:
                    payload[options[option]] = [
                        item.strip() for item in value.split(",") if item.strip()
                    ]
                index += 2
            payload["acknowledge_untrusted_sandbox"] = acknowledged
        else:
            # Pass unknown action names to the router so they are rejected and audited.
            payload = {}

        response = runtime.dispatch_body_task({
            "task_id": "pc-cli-" + uuid.uuid4().hex,
            "action": action,
            "payload": payload,
        })
        _dump(response, limit=12000)
    elif command == "/attestor-verify":
        result = await asyncio.to_thread(runtime.verify_attestor_deployment)
        _dump(result, limit=12000)
    elif command == "/approve":
        if len(parts) != 2:
            print("Usage: /approve <candidate_id>")
        else:
            result = await asyncio.to_thread(runtime.handle_approval, parts[1])
            _dump(result, limit=12000)
    elif command == "/dashboard":
        _dump(runtime.dashboard_report(), limit=16000)
    elif command == "/evolve":
        print("[PIKA] Running evolution cycle...")
        result = await asyncio.to_thread(runtime.evolve)
        print("[PIKA] Observation, reflection and planning completed.")
        _dump({
            "inventory": result.get("inventory"),
            "reflection": result.get("reflection"),
            "plan": result.get("plan"),
            "self_awareness": result.get("self_awareness"),
            "capability_map": result.get("capability_map"),
            "uncertainty": result.get("uncertainty"),
            "resource_governor": result.get("resource_governor"),
            "resource_throttle": result.get("resource_throttle"),
            "verified_self_improvement": result.get("verified_self_improvement"),
            "verified_patch_pipeline": result.get("verified_patch_pipeline"),
            "evolution_dashboard": result.get("evolution_dashboard"),
            "synthesis_mode": getattr(getattr(runtime, "verified_patch_pipeline", None), "synthesis_mode", None),
            "external_ai_bypassed": getattr(getattr(runtime, "verified_patch_pipeline", None), "external_ai_bypassed", None),
            "capability_pipeline": result.get("capability_pipeline"),
            "live_analysis": result.get("live_analysis"),
        }, limit=250000)
    elif command == "/sleep":
        if len(parts) > 2 or (len(parts) == 2 and parts[1] != "--force"):
            print("Usage: /sleep [--force]")
        else:
            force = len(parts) == 2 and parts[1] == "--force"
            result = await asyncio.to_thread(runtime.run_sleep_cycle, force)
            _dump(result, limit=24000)
    # PIKA_VERIFIED_SELF_IMPROVEMENT_V1
    elif command == "/self-improve":
        from core.verified_self_improvement import VerifiedSelfImprovement
        engine = VerifiedSelfImprovement(runtime.root)
        action = parts[1].lower() if len(parts) > 1 else "build"
        if action == "verify":
            result = await asyncio.to_thread(engine.verify_plan)
        elif action == "status":
            result = engine.status()
        elif action == "build":
            result = await asyncio.to_thread(engine.build_plan)
        else:
            result = {"success": False, "error": "Usage: /self-improve [build|verify|status]"}
        _dump(result, limit=18000)
    elif command == "/bundles":
        _dump(runtime.evolution.capability_bundles.list_staged_bundles(limit=100), limit=16000)
    elif command == "/bundle-stage":
        if len(parts) < 5 or "--files" not in parts:
            print("Usage: /bundle-stage <source_root> <name> --files path1.py,path2.py [--tests tests/test_x.py]")
        else:
            from core.native_cognition import NativeCognitionEngine
            source_root, bundle_name = parts[1], parts[2]
            files_index = parts.index("--files")
            include_paths = [
                value.strip() for value in parts[files_index + 1].split(",")
                if value.strip()
            ] if files_index + 1 < len(parts) and not parts[files_index + 1].startswith("--") else []
            test_paths = []
            if "--tests" in parts:
                tests_index = parts.index("--tests")
                test_paths = [
                    value.strip() for value in parts[tests_index + 1].split(",")
                    if value.strip()
                ] if tests_index + 1 < len(parts) and not parts[tests_index + 1].startswith("--") else []
            if not include_paths:
                print("Blocked: provide at least one comma-separated Python source path.")
            else:
                result = await asyncio.to_thread(
                    NativeCognitionEngine(runtime.root).stage_capability_bundle,
                    source_root,
                    name=bundle_name,
                    include_paths=include_paths,
                    test_paths=test_paths,
                )
                _dump(result, limit=12000)
    elif command == "/self-analyze":
        from core.native_cognition import NativeCognitionEngine
        result = await asyncio.to_thread(NativeCognitionEngine(runtime.root).analyze_self)
        _dump(result, limit=12000)
    elif command == "/learn":
        if len(parts) < 2:
            print("Usage: /learn owner/repo [owner/repo ...]")
        else:
            from core.native_cognition import NativeCognitionEngine
            result = await asyncio.to_thread(NativeCognitionEngine(runtime.root).learn_repositories, parts[1:])
            _dump(result, limit=12000)
    elif command == "/mind":
        from core.mind.__main__ import run as run_mind
        try:
            _dump(run_mind(shlex.split(line)[1:], root=runtime.root), limit=16000)
        except (SystemExit, OSError, ValueError) as exc:
            print(f"/mind: {exc}")
    elif command == "/platform":
        words, try_run = parts[1:], 0
        if "--try" in words:
            index = words.index("--try")
            value = words[index + 1] if index + 1 < len(words) else ""
            try_run = int(value) if value.isdigit() else 0
            words = words[:index] + words[index + 2:]
        if not words:
            print("Usage: /platform <topic or https repo URL> [--try N]")
        else:
            from core.platform_learning import PlatformLearner
            urls = tuple(word for word in words if word.startswith("https://"))
            topic = " ".join(word for word in words if word not in urls)
            result = await asyncio.to_thread(
                PlatformLearner(runtime.root).run_cycle, topic, urls=urls, try_run=try_run,
            )
            knowledge = getattr(getattr(runtime, "brain", None), "github_knowledge", None)
            if knowledge is not None:
                knowledge._load_index()
            _dump(result, limit=16000)
    elif command == "/research":
        if len(parts) < 2:
            print("Usage: /research <url-or-local-file> [--type auto|rfc|paper|technical]")
        else:
            source = parts[1]
            source_type = "auto"
            if "--type" in parts:
                type_index = parts.index("--type")
                if type_index + 1 >= len(parts):
                    print("Usage: /research <url-or-local-file> --type <auto|rfc|paper|technical>")
                    return True
                source_type = parts[type_index + 1]
            result = await asyncio.to_thread(runtime.ingest_public_research, source, source_type)
            _dump(result, limit=16000)
    elif command == "/research-claims":
        raw_limit = parts[1] if len(parts) > 1 else "20"
        try:
            limit = int(raw_limit)
            result = await asyncio.to_thread(runtime.list_research_claims, limit)
        except ValueError:
            result = {"success": False, "error": "limit must be an integer"}
        _dump(result, limit=16000)
    elif command == "/research-experiment":
        if len(parts) < 2:
            print("Usage: /research-experiment <claim_id> [--repo owner/name --target source/path.py]")
        else:
            options = {}
            index = 2
            while index < len(parts):
                option = parts[index]
                if option not in {"--repo", "--target"} or index + 1 >= len(parts):
                    options = {}
                    break
                options[option] = parts[index + 1]
                index += 2
            if options and set(options) != {"--repo", "--target"}:
                result = {"success": False, "error": "--repo and --target must be supplied together"}
            elif options:
                result = await asyncio.to_thread(
                    runtime.create_research_experiment, parts[1],
                    repository=options["--repo"], target=options["--target"]
                )
            elif len(parts) == 2:
                result = await asyncio.to_thread(runtime.create_research_experiment, parts[1])
            else:
                result = {"success": False, "error": "invalid research experiment options"}
            _dump(result, limit=16000)
    elif command == "/research-execute":
        if len(parts) != 2:
            print("Usage: /research-execute <experiment_id>")
        else:
            result = await asyncio.to_thread(runtime.execute_research_experiment, parts[1])
            _dump(result, limit=16000)
    elif command == "/recall":
        if len(parts) < 2:
            print("Usage: /recall <query>")
        else:
            result = await asyncio.to_thread(runtime.associative_recall, " ".join(parts[1:]))
            _dump({"results": result, "count": len(result)}, limit=16000)
    elif command == "/plan":
        if len(parts) < 2:
            print("Usage: /plan <goal>")
        else:
            result = await asyncio.to_thread(runtime.plan_goal, " ".join(parts[1:]))
            _dump(result, limit=16000)
    elif command == "/knowledge":
        if len(parts) < 2:
            print("Usage: /knowledge search terms")
        else:
            from core.native_cognition import NativeCognitionEngine
            query = " ".join(parts[1:])
            result = await asyncio.to_thread(NativeCognitionEngine(runtime.root).search_code, query)
            result["associative_concepts"] = await asyncio.to_thread(runtime.associative_recall, query)
            _dump(result, limit=16000)
    elif command == "/goals":
        _print_goals(runtime)
    elif command == "/memory":
        _dump(runtime.memory_status())
    elif command == "/inspect":
        print("[PIKA] Read-only architecture inspection. Project code is not imported or executed.")
        result = await asyncio.to_thread(runtime.inspect_architecture)
        _dump({
            "source_summary": result.get("source_summary"),
            "capabilities": result.get("capabilities"),
            "findings": result.get("findings"),
            "proposals": result.get("proposals"),
            "governance": result.get("governance"),
            "self_awareness": result.get("self_awareness"),
            "capability_map": result.get("capability_map"),
            "uncertainty": result.get("uncertainty"),
        }, limit=16000)
    elif command == "/candidates":
        _print_candidates(runtime)
    elif command == "/candidate" and len(parts) == 2:
        _dump(runtime.inspect_candidate(parts[1]), limit=12000)
    elif command == "/diagnose":
        if len(parts) < 4 or parts[-1] != "--i-understand-not-os-sandboxed":
            print("Blocked. Exact syntax requires explicit acknowledgement:")
            print("/diagnose <candidate_id> <tests/file.py> --i-understand-not-os-sandboxed")
        else:
            result = await asyncio.to_thread(
                runtime.run_local_diagnostics,
                parts[1], parts[2], acknowledged_not_os_sandboxed=True,
            )
            _dump(result, limit=10000)
    else:
        print("Unknown command. Enter /help or send a normal task.")
    return True


async def _run_task(runtime: PIKALiveRuntime, task: str) -> None:
    print("\n[PIKA BRAIN] Thinking...")
    result = await runtime.think(task)
    _show_result(result)


async def interactive(runtime: PIKALiveRuntime, heartbeat_seconds: int) -> None:
    print("\n" + "=" * 68)
    print("PIKA LIVE AUTONOMOUS SESSION")
    print("Brain: ONLINE | Native cognition: ONLINE | Persistent Memory: ONLINE | Evolution heartbeat: ONLINE")
    print("External LLM/API: DISABLED | GitHub learning: /learn owner/repo")
    print("Self-repair: staged proposals enabled; execution/promotion safety-gated")
    print("Type /help for commands. Type /quit to stop. Use /pc to inspect the PC body.\n")

    stop = asyncio.Event()
    busy = asyncio.Event()
    heartbeat = asyncio.create_task(_heartbeat(runtime, stop, busy, heartbeat_seconds))
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "PIKA > ")
            except EOFError:
                break
            except KeyboardInterrupt:
                print("\n[PIKA] Use /quit to close the session cleanly.")
                continue
            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                keep_running = await _handle_command(runtime, line)
                if not keep_running:
                    break
                continue
            busy.set()
            try:
                await _run_task(runtime, line)
            except Exception as exc:
                print(f"[PIKA ERROR] {type(exc).__name__}: {exc}")
            finally:
                busy.clear()
    finally:
        stop.set()
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass
    print("\nPIKA LIVE SESSION CLOSED")


async def main() -> int:
    parser = argparse.ArgumentParser(description="PIKA continuous live brain")
    parser.add_argument("task", nargs="*", help="Optional one-shot task; omit to start the interactive live session")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent))
    parser.add_argument(
        "--attestor-config",
        default=os.getenv("PIKA_ATTESTOR_CONFIG"),
        help="Optional host-managed JSON file with pinned Ed25519 public keys; omitted means deny-all trust.",
    )
    parser.add_argument("--heartbeat", type=int, default=int(os.getenv("PIKA_HEARTBEAT_SECONDS", "300")))
    args = parser.parse_args()
    if args.heartbeat < 30:
        parser.error("--heartbeat must be at least 30 seconds")

    root = Path(args.root).expanduser().resolve()
    attestor_policy = None
    if args.attestor_config:
        try:
            attestor_policy = load_attestor_trust_policy(
                args.attestor_config, project_root=root
            )
        except Exception as exc:
            parser.error(f"Attestor configuration rejected: {type(exc).__name__}: {exc}")

    print("[PIKA] Initializing live architecture...")
    print("[PIKA] Attestor trust:", "PINNED" if attestor_policy else "DENY-ALL (no host config)")
    runtime = PIKALiveRuntime.build(root, attestor_policy=attestor_policy)
    try:
        result = await asyncio.to_thread(runtime.evolve)
        print("[PIKA] Initial evolution cycle complete:", result.get("state", {}).get("last_cycle"))
    except Exception as exc:
        print(f"[PIKA] Initial evolution cycle unavailable: {type(exc).__name__}: {exc}")

    if args.task:
        task = " ".join(args.task).strip()
        result = await runtime.think(task)
        _show_result(result)
        return 0 if result.get("success") else 1

    await interactive(runtime, args.heartbeat)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nPIKA Live stopped.")
