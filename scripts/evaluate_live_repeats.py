"""Run a fixed set of 30 model scenarios in three independently recorded rounds."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate_live_agent import DATASET, write_report

MANIFEST = ROOT / "evals/datasets/evaluation_acceptance_v1.json"


def summarize(case_ids, rounds):
    by_case = {}
    for case_id in case_ids:
        rows = [
            row
            for report in rounds
            for row in report["results"]
            if row["id"] == case_id
        ]
        graded = [row for row in rows if row["status"] in {"passed", "failed"}]
        by_case[case_id] = {
            "observed": len(rows),
            "graded": len(graded),
            "passed": sum(row["status"] == "passed" for row in graded),
            "statuses": dict(Counter(row["status"] for row in rows)),
        }
    complete = [row for row in by_case.values() if row["graded"] == 3]
    round_pass_rates = []
    for report in rounds:
        grades = [
            row for row in report["results"] if row["status"] in {"passed", "failed"}
        ]
        rate = (
            sum(row["status"] == "passed" for row in grades) / len(case_ids)
            if len(grades) == len(case_ids)
            else None
        )
        round_pass_rates.append(rate)
    return {
        "scenarios": len(case_ids),
        "planned_observations": len(case_ids) * 3,
        "fully_graded_scenarios": len(complete),
        "variable_outcome_scenarios": sum(0 < row["passed"] < 3 for row in complete),
        "round_pass_rates": round_pass_rates,
        "round_pass_rate_sample_sd": statistics.stdev(round_pass_rates)
        if len(round_pass_rates) == 3
        and all(rate is not None for rate in round_pass_rates)
        else None,
        "per_scenario": by_case,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--model-rpm", type=int, default=6)
    parser.add_argument("--profile")
    args = parser.parse_args()
    if args.model_rpm < 1:
        parser.error("--model-rpm must be positive")
    manifest = json.loads(MANIFEST.read_bytes())
    if sha256(DATASET.read_bytes()).hexdigest() != manifest["live_dataset_sha256"]:
        parser.error("Live dataset changed since repeat cases were frozen")
    ids = sorted(
        case_id
        for group in manifest["live_repeat_case_ids"].values()
        for case_id in group
    )
    if len(set(ids)) != len(ids) or len(ids) != 30:
        parser.error("Manifest must select 30 unique scenarios")
    args.report_dir.mkdir(parents=True, exist_ok=True)
    rounds = []
    for index in range(1, 4):
        path = args.report_dir / f"round-{index}.json"
        command = [
            sys.executable,
            str(ROOT / "scripts/evaluate_live_agent.py"),
            "--report",
            str(path),
            "--concurrency",
            "1",
            "--stop-on-rate-limit",
            "--model-rpm",
            str(args.model_rpm),
            *(flag for case_id in ids for flag in ("--case", str(case_id))),
        ]
        if path.exists():
            command.append("--resume")
        if args.profile:
            command.extend(("--profile", args.profile))
        result = subprocess.run(command, cwd=ROOT, check=False)
        if not path.exists():
            raise SystemExit(result.returncode or 1)
        report = json.loads(path.read_bytes())
        rounds.append(report)
        summary = summarize(ids, rounds)
        summary["stopped_reason"] = report.get("stopped_reason")
        write_report(summary, args.report_dir / "summary.json")
        if summary["stopped_reason"]:
            return 1
    return int(summary["fully_graded_scenarios"] != len(ids))


if __name__ == "__main__":
    sys.exit(main())
