"""Run the versioned offline contract suite for Supervisor routing."""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.agent.supervisor import HybridSupervisorRouter

DEFAULT_DATASET = PROJECT_ROOT / "evals" / "datasets" / "supervisor_routing_v1.jsonl"


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        case = json.loads(line)
        if not all(
            isinstance(case.get(field), str)
            for field in ("id", "message", "expected_route")
        ):
            raise ValueError(f"{path}:{line_number}: invalid routing case")
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: no cases found")
    return cases


async def evaluate_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for case in cases:
        semantic_calls = 0

        async def semantic_router(message, context):
            nonlocal semantic_calls
            del message, context
            semantic_calls += 1
            decision = case.get("semantic_decision")
            if not isinstance(decision, dict):
                raise AssertionError(
                    f"{case['id']}: deterministic case unexpectedly used semantic routing"
                )
            return decision

        decision = await HybridSupervisorRouter(semantic_router).route(case["message"])
        passed = decision.route == case["expected_route"]
        results.append(
            {
                "id": case["id"],
                "expected_route": case["expected_route"],
                "actual_route": decision.route,
                "semantic_router_calls": semantic_calls,
                "passed": passed,
            }
        )
    passed_count = sum(result["passed"] for result in results)
    by_route = Counter(item["expected_route"] for item in results)
    correct_by_route = Counter(
        item["expected_route"] for item in results if item["passed"]
    )
    confusion = Counter(
        (item["expected_route"], item["actual_route"])
        for item in results
        if not item["passed"]
    )
    return {
        "evaluation": "supervisor_routing_v1",
        "total": len(results),
        "passed": passed_count,
        "accuracy": round(passed_count / len(results), 4),
        "route_metrics": {
            route: {
                "total": total,
                "passed": correct_by_route[route],
                "accuracy": round(correct_by_route[route] / total, 4),
            }
            for route, total in sorted(by_route.items())
        },
        "routing_errors": [
            {"expected": expected, "actual": actual, "count": count}
            for (expected, actual), count in sorted(confusion.items())
        ],
        "cases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = asyncio.run(evaluate_cases(load_cases(args.dataset)))
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
