"""Run the versioned offline engineering gates and return one release report."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATES = {
    "agent": ("evaluate_agent.py", "--mode", "offline", "--require-all-pass"),
    "routing": ("evaluate_supervisor_routing.py",),
    "tool_budget": (
        "evaluate_tool_budget.py",
        "--budgets",
        "1",
        "2",
        "3",
        "4",
        "--include-variants",
    ),
    "context": ("evaluate_context_compaction.py",),
    "memory_continuity": ("evaluate_memory_continuity.py",),
    "stateful_workflows": ("evaluate_stateful_agent.py", "--mode", "offline"),
    "grounding": ("evaluate_knowledge_grounding.py",),
    "retrieval": ("evaluate_retrieval.py",),
    "migration": ("evaluate_langgraph_migration.py", "--mode", "offline"),
    "demo_retrieval": ("evaluate_demo_retrieval.py",),
    "api_smoke": (
        "benchmark_agent_api.py",
        "--requests",
        "8",
        "--concurrency",
        "2",
        "--warmup",
        "2",
        "--runs",
        "1",
        "--max-error-rate",
        "0",
    ),
    "stream_smoke": (
        "benchmark_agent_api.py",
        "--stream",
        "--requests",
        "8",
        "--concurrency",
        "2",
        "--warmup",
        "2",
        "--runs",
        "1",
        "--max-error-rate",
        "0",
    ),
}


def run_gate(command: tuple[str, ...]) -> dict:
    try:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / command[0]), *command[1:]],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
        report = json.loads(completed.stdout)
    except subprocess.TimeoutExpired:
        return {"passed": False, "reason": "timeout"}
    except json.JSONDecodeError:
        return {
            "passed": False,
            "reason": "invalid_report",
            "exit_code": completed.returncode,
        }
    return {
        "passed": completed.returncode == 0,
        "exit_code": completed.returncode,
        "report": report,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    gates = {name: run_gate(command) for name, command in GATES.items()}
    # These evaluators report metrics even when their CLI exits successfully.
    routing = gates["routing"].get("report", {})
    gates["routing"]["passed"] &= (
        bool(routing.get("total")) and routing.get("passed") == routing["total"]
    )
    budget = gates["tool_budget"].get("report", {})
    gates["tool_budget"]["passed"] &= budget.get("selected_budget") is not None
    context = gates["context"].get("report", [])
    gates["context"]["passed"] &= bool(context) and all(
        case["passed"] for case in context
    )
    grounding = gates["grounding"].get("report", {})
    gates["grounding"]["passed"] &= (
        bool(grounding.get("case_count"))
        and grounding.get("rules_correct") == grounding["case_count"]
    )
    retrieval = gates["retrieval"].get("report", {})
    gates["retrieval"]["passed"] &= bool(
        retrieval.get("answerable", {}).get("case_count")
    ) and bool(retrieval.get("unanswerable", {}).get("case_count"))
    result = {
        "mode": "offline",
        "dataset_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((ROOT / "evals" / "datasets").glob("*.jsonl"))
        },
        "retrieval_fixture_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(
                (ROOT / "evals" / "fixtures" / "retrieval_sources").glob("*.md")
            )
        },
        "passed": all(gate["passed"] for gate in gates.values()),
        "gates": gates,
    }
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        args.report.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
