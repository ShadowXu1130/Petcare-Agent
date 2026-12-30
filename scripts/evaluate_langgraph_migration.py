"""Validate or run deterministic LangGraph migration contract scenarios."""

import argparse
import io
import json
import sys
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DATASET = PROJECT_ROOT / "evals" / "datasets" / "langgraph_migration_v1.jsonl"


def load_dataset(path: Path) -> list[dict]:
    cases = []
    seen_ids = set()
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON on line {line_number}: {exc.msg}") from exc
        required = {"id", "task", "test", "checks"}
        missing = required - set(case) if isinstance(case, dict) else required
        if missing:
            raise ValueError(f"Line {line_number} is missing fields: {sorted(missing)}")
        if case["id"] in seen_ids:
            raise ValueError(f"Duplicate scenario id '{case['id']}'.")
        if not case["test"].startswith("tests."):
            raise ValueError(f"Scenario '{case['id']}' must target the tests package.")
        if not isinstance(case["checks"], list) or not case["checks"]:
            raise ValueError(f"Scenario '{case['id']}' needs at least one check.")
        suite = unittest.defaultTestLoader.loadTestsFromName(case["test"])
        if suite.countTestCases() != 1:
            raise ValueError(
                f"Scenario '{case['id']}' must resolve to exactly one test case."
            )
        seen_ids.add(case["id"])
        cases.append(case)
    if not cases:
        raise ValueError("The dataset contains no scenarios.")
    return cases


def run_case(case: dict) -> dict:
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.loadTestsFromName(case["test"])
    result = unittest.TextTestRunner(stream=stream, verbosity=2, buffer=True).run(suite)
    passed = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
    return {
        "id": case["id"],
        "task": case["task"],
        "status": "passed" if passed else "skipped" if result.skipped else "failed",
        "checks": case["checks"],
        "test": case["test"],
        **({"diagnostics": stream.getvalue()} if not passed else {}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--mode", choices=("validate", "offline"), default="validate")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    cases = load_dataset(args.dataset)
    if args.case:
        selected = set(args.case)
        cases = [case for case in cases if case["id"] in selected]
        missing = selected - {case["id"] for case in cases}
        if missing:
            raise ValueError(f"Unknown scenario ids: {sorted(missing)}")

    results = [run_case(case) for case in cases] if args.mode == "offline" else []
    task_counts = Counter(case["task"] for case in cases)
    passed = sum(result["status"] == "passed" for result in results)
    report = {
        "mode": args.mode,
        "dataset": str(args.dataset.resolve()),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scenario_count": len(cases),
        "task_counts": dict(sorted(task_counts.items())),
        "attempted": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "pass_rate": passed / len(results) if results else None,
        "model_calls": 0,
        "external_network": False,
        "results": results,
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    return 0 if not results or passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
