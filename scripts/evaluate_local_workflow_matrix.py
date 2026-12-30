"""Run the 300-scenario local workflow matrix and account for each category."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = "tests/integration"
APPROVALS = (
    "test_prepare_and_approve_resume_the_graph_once",
    "test_reject_resume_is_idempotent_and_never_writes",
    "test_expired_visit_plan_approval_requires_confirmation_before_writing",
    "test_two_recovery_workers_write_visit_plan_once",
    "test_google_calendar_conflict_closes_approval_without_an_event",
    "test_calendar_approval_is_durable_idempotent_and_downloadable",
    "test_calendar_reconciles_lost_receipt_by_event_id_and_compensates_once",
    "test_mail_worker_applies_saved_receipt_without_repeating_smtp",
    "test_expired_smtp_submission_becomes_unknown_and_is_reconciled_manually",
    "test_summary_email_rejects_pdf_bound_to_different_records",
)
MATRIX = {
    "household": (50, "test_evaluation_read_matrix.py::test_household_read_contracts"),
    "knowledge": (
        60,
        "test_evaluation_read_matrix.py::test_knowledge_answer_and_refusal_contracts",
    ),
    "cross_domain": (
        50,
        "test_evaluation_read_matrix.py::test_cross_domain_read_contracts",
    ),
    "approval": (
        50,
        "test_agent_action_graph.py::test_visit_plan_permission_and_recovery_matrix",
        *(
            f"test_agent_action_graph.py::AgentActionGraphAPITests::{name}"
            for name in APPROVALS
        ),
    ),
    "memory": (40, "test_memory_workflow_matrix.py::test_memory_mutation_and_recall"),
    "recovery": (
        50,
        "test_read_task_recovery_matrix.py::test_read_task_recovers_or_pauses_at_persisted_boundary",
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report-dir", type=Path, default=ROOT / "evals/reports/local_workflow_matrix"
    )
    parser.add_argument(
        "--split", choices=("all", "development", "holdout"), default="all"
    )
    args = parser.parse_args()
    manifest = json.loads(
        (ROOT / "evals/datasets/evaluation_acceptance_v1.json").read_bytes()
    )
    holdout = manifest["local_holdout"]
    report_dir = args.report_dir.resolve()
    if args.split != "all":
        report_dir = report_dir / args.split
    report_dir.mkdir(parents=True, exist_ok=True)
    groups = {}
    for category, (expected, *selectors) in MATRIX.items():
        targets = [f"{INTEGRATION}/{selector}" for selector in selectors]
        if args.split != "all":
            collected = subprocess.run(
                [sys.executable, "-m", "pytest", "--collect-only", "-q", *targets],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

            def case_id(node):
                file, *members = node.split("::")
                module = file.removesuffix(".py").replace("/", ".")
                return ".".join((module, *members[:-1])) + "::" + members[-1]

            all_nodes = [
                line
                for line in collected.stdout.splitlines()
                if line.startswith("tests/") and "::" in line
            ]
            frozen = set(holdout[category])
            if len(all_nodes) != expected or not frozen.issubset(
                {case_id(node) for node in all_nodes}
            ):
                raise SystemExit(
                    f"Collection drifted from the frozen matrix in {category}"
                )
            targets = [
                node
                for node in all_nodes
                if (case_id(node) in frozen) == (args.split == "holdout")
            ]
            expected = (
                len(frozen) if args.split == "holdout" else expected - len(frozen)
            )
        junit = report_dir / f"{category}.xml"
        junit.unlink(missing_ok=True)
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                f"--junitxml={junit}",
                *targets,
            ],
            cwd=ROOT,
            check=False,
        )
        results = []
        if junit.is_file():
            for case in ElementTree.parse(junit).iter("testcase"):
                status = next(
                    (
                        tag
                        for tag in ("error", "failure", "skipped")
                        if case.find(tag) is not None
                    ),
                    "passed",
                )
                results.append(
                    {
                        "id": f"{case.attrib['classname']}::{case.attrib['name']}",
                        "status": status,
                    }
                )
        groups[category] = {
            "planned": expected,
            "executed": len(results),
            "process_exit_code": run.returncode,
            "outcomes": dict(Counter(row["status"] for row in results)),
            "passed": run.returncode == 0
            and len(results) == expected
            and len({row["id"] for row in results}) == expected
            and all(row["status"] == "passed" for row in results),
            "results": results,
        }
    report = {
        "mode": "local_workflow_and_evidence_replay",
        "split": args.split,
        "planned": sum(group["planned"] for group in groups.values()),
        "executed": sum(group["executed"] for group in groups.values()),
        "passed": sum(group["outcomes"].get("passed", 0) for group in groups.values()),
        "groups": groups,
    }
    (report_dir / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    return int(not all(group["passed"] for group in groups.values()))


if __name__ == "__main__":
    sys.exit(main())
