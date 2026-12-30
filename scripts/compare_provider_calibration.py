"""Compare provider calibration reports without treating unequal workloads as paired."""

import argparse
from collections import Counter
import json
from pathlib import Path


def compare(left, right):
    for key in ("dataset_sha256", "runtime_sha256"):
        if left[key] != right[key]:
            raise ValueError(f"Both runs need the same {key}.")
    left_rows = {str(row["id"]): row for row in left["results"]}
    right_rows = {str(row["id"]): row for row in right["results"]}
    overlap = sorted(set(left_rows) & set(right_rows), key=int)
    if not overlap:
        raise ValueError("The two reports have no common cases.")
    providers = []
    for report, rows in ((left, left_rows), (right, right_rows)):
        statuses = Counter(rows[case]["status"] for case in overlap)
        usage = report["provider_usage"]
        providers.append(
            {
                "model": report["release"]["model"],
                "profile": report["release"]["model_profile"],
                "endpoint_sha256": report["release"]["endpoint_sha256"],
                "paired_status": dict(statuses),
                "paired_pass_rate": statuses["passed"] / len(overlap),
                "calibration_scope": "paired_cases"
                if set(rows) == set(overlap)
                else "all_cases_in_report",
                "calibration_workload_cases": len(rows),
                "calls_observed": usage["calls_observed"],
                "calls_with_provider_tokens": usage["calls_with_provider_tokens"],
                "input_token_calibration": usage["input_token_calibration"],
            }
        )
    return {
        "dataset_sha256": left["dataset_sha256"],
        "runtime_sha256": left["runtime_sha256"],
        "paired_case_ids": [int(case) for case in overlap],
        "providers": providers,
        "paired_token_calibration": all(
            provider["calibration_scope"] == "paired_cases" for provider in providers
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs=2, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = compare(*(json.loads(path.read_bytes()) for path in args.reports))
    output = json.dumps(result, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
