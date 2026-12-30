"""Select the smallest ReAct tool budget that covers the versioned task set.

This is a deterministic orchestration evaluation. It does not claim that the
model will choose the correct tools; it verifies how many correctly selected
tool calls each specialist needs and that the production graph enforces the
configured per-specialist budget. UI handoffs and approved side effects are
reported separately because they do not consume the read-agent ReAct budget.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.agent.react_graph import BoundedReActGraph

DEFAULT_DATASET = PROJECT_ROOT / "evals" / "datasets" / "tool_budget_v1.jsonl"


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        case = json.loads(line)
        specialists = case.get("specialists")
        if (
            not isinstance(case.get("id"), str)
            or not isinstance(case.get("category"), str)
            or not isinstance(specialists, dict)
        ):
            raise ValueError(f"{path}:{line_number}: invalid budget case")
        for specialist, sequence in specialists.items():
            if specialist not in {"knowledge", "household"} or not isinstance(
                sequence, list
            ):
                raise ValueError(f"{path}:{line_number}: invalid specialist")
            if not all(isinstance(name, str) and name for name in sequence):
                raise ValueError(f"{path}:{line_number}: invalid tool sequence")
        if case.get("workflow") is not None and not isinstance(case["workflow"], str):
            raise ValueError(f"{path}:{line_number}: invalid workflow")
        operations = case.get("post_handoff_operations", [])
        if not isinstance(operations, list) or not all(
            isinstance(name, str) and name for name in operations
        ):
            raise ValueError(f"{path}:{line_number}: invalid post-handoff operations")
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases found")
    return cases


async def evaluate_specialist(
    *,
    case: dict[str, Any],
    specialist: str,
    sequence: list[str],
    budget: int,
    repair_first: bool = False,
    reserve_one_correction: bool = False,
) -> dict[str, Any]:
    executed: list[str] = []
    repaired = not repair_first
    correction_observed = False
    effective_budget = budget + int(reserve_one_correction)

    async def call_model(messages, tool_choice):
        del messages, tool_choice
        if len(executed) >= len(sequence):
            return {"role": "assistant", "content": "done"}
        name = sequence[len(executed)]
        step = len(executed)
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": f"{case['id']}-{specialist}-{step}-{'valid' if repaired else 'invalid'}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(
                            {"evaluation_step": step if repaired else "invalid"}
                        ),
                    },
                }
            ],
        }

    async def execute_tools(requested_calls, requested_count):
        nonlocal repaired, correction_observed
        name = requested_calls[0]["function"]["name"]
        if repaired:
            executed.append(name)
            output = {"ok": True, "step": len(executed)}
        else:
            repaired = True
            output = {"error": "invalid_arguments", "retryable": True}
            correction_observed = True
        return (
            [
                {
                    "role": "tool",
                    "tool_call_id": requested_calls[0]["id"],
                    "content": json.dumps(output),
                }
            ],
            [name] if output.get("ok") else [],
            [(name, output)],
            requested_count + 1,
        )

    def finalize(message, selected_tools, tool_outputs):
        del message, tool_outputs
        return {"reply": "done", "selected_tools": selected_tools}

    graph = BoundedReActGraph(
        call_model=call_model,
        execute_tools=execute_tools,
        finalize=finalize,
        initial_tool_choice="auto",
        max_tool_calls=effective_budget,
        max_tool_rounds=effective_budget,
        max_model_calls=effective_budget + 1,
        continue_after_tools=(
            lambda state: (
                len(executed) == len(sequence)
                or state["requested_tool_call_count"] < budget
                or correction_observed
            )
        )
        if reserve_one_correction
        else None,
    )
    result = await graph.graph.ainvoke(
        {
            "messages": [{"role": "user", "content": case.get("message", "")}],
            "requested_tool_call_count": 0,
            "selected_tools": [],
            "tool_outputs": [],
        }
    )
    passed = executed == sequence and result["stop_reason"] == "model_final"
    return {
        "specialist": specialist,
        "required_tool_calls": len(sequence),
        "executed_tools": executed,
        "logical_attempts": result["requested_tool_call_count"],
        "stop_reason": result["stop_reason"],
        "passed": passed,
    }


async def evaluate_case(
    case: dict[str, Any],
    budget: int,
    *,
    repair_first: bool = False,
    reserve_one_correction: bool = False,
) -> dict[str, Any]:
    specialist_results = [
        await evaluate_specialist(
            case=case,
            specialist=specialist,
            sequence=sequence,
            budget=budget,
            repair_first=repair_first,
            reserve_one_correction=reserve_one_correction,
        )
        for specialist, sequence in case["specialists"].items()
    ]
    max_required = max(
        (item["required_tool_calls"] for item in specialist_results), default=0
    )
    return {
        "id": case["id"],
        "category": case["category"],
        "max_required_per_specialist": max_required,
        "total_read_tool_calls": sum(
            item["required_tool_calls"] for item in specialist_results
        ),
        "workflow": case.get("workflow"),
        "post_handoff_operations": case.get("post_handoff_operations", []),
        "specialists": specialist_results,
        "passed": all(item["passed"] for item in specialist_results),
    }


async def evaluate_variants(cases: list[dict[str, Any]], budgets: list[int]) -> dict:
    """Compare a task-family allocation and exercise one parameter correction."""
    variants = {}
    candidates = [(f"fixed_{budget}", [budget] * len(cases)) for budget in budgets]
    candidates.extend(
        (f"fixed_{budget}_with_correction_reserve", [budget] * len(cases))
        for budget in budgets
        if budget + 1 in budgets
    )
    candidates.append(
        (
            "by_task_family",
            [3 if case["category"] in {"both", "map"} else 2 for case in cases],
        )
    )
    for name, allocations in candidates:
        scenarios = {}
        for label, repair in (
            ("scripted_path", False),
            ("invalid_first_parameters", True),
        ):
            results = [
                await evaluate_case(
                    case,
                    budget,
                    repair_first=repair,
                    reserve_one_correction=name.endswith("_with_correction_reserve"),
                )
                for case, budget in zip(cases, allocations)
                if not repair or case["specialists"]
            ]
            scenarios[label] = {
                "passed": sum(case["passed"] for case in results),
                "total": len(results),
                "logical_attempts": sum(
                    branch["logical_attempts"]
                    for case in results
                    for branch in case["specialists"]
                ),
                "failed_cases": [case["id"] for case in results if not case["passed"]],
            }
        variants[name] = scenarios
    return variants


async def evaluate_budgets(
    cases: list[dict[str, Any]], budgets: list[int], target_pass_rate: float
) -> dict[str, Any]:
    summaries = []
    for budget in budgets:
        results = [await evaluate_case(case, budget) for case in cases]
        pass_rate = sum(item["passed"] for item in results) / len(results)
        summaries.append(
            {
                "budget": budget,
                "passed": sum(item["passed"] for item in results),
                "total": len(results),
                "pass_rate": round(pass_rate, 4),
                "category_passed": {
                    category: sum(
                        item["passed"]
                        for item in results
                        if item["category"] == category
                    )
                    for category in sorted({item["category"] for item in results})
                },
                "cases": results,
            }
        )
    selected = next(
        (item["budget"] for item in summaries if item["pass_rate"] >= target_pass_rate),
        None,
    )
    return {
        "evaluation": "tool_budget_v1",
        "budget_scope": "per_specialist_read_react",
        "case_count": len(cases),
        "workflow_handoffs_excluded": True,
        "approved_side_effects_excluded": True,
        "target_pass_rate": target_pass_rate,
        "selected_budget": selected,
        "summaries": summaries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--budgets", type=int, nargs="+", default=[1, 2, 3, 4])
    parser.add_argument("--target-pass-rate", type=float, default=1.0)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--include-variants", action="store_true")
    args = parser.parse_args()
    if not 0 < args.target_pass_rate <= 1:
        parser.error("--target-pass-rate must be in (0, 1]")
    if not args.budgets or min(args.budgets) < 1:
        parser.error("budgets must be positive integers")
    cases = load_cases(args.dataset)
    budgets = sorted(set(args.budgets))
    report = asyncio.run(evaluate_budgets(cases, budgets, args.target_pass_rate))
    if args.include_variants:
        report["variants"] = asyncio.run(evaluate_variants(cases, budgets))
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["selected_budget"] is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
