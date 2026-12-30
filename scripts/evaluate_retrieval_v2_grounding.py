"""Replay retrieved evidence through the production answer verifier without a model."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.retrieval import load_markdown_documents
from backend.app.services.mcp_agent import MCPToolCallingAgent


def main():
    reports = ROOT / "evals/reports"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--retrieval-report",
        type=Path,
        default=reports / "retrieval_v2_local_vector_matrix.json",
    )
    parser.add_argument(
        "--report", type=Path, default=reports / "retrieval_v2_grounding_replay.json"
    )
    args = parser.parse_args()
    source = json.loads(args.retrieval_report.read_bytes())
    cases = {
        row["id"]: row
        for row in map(
            json.loads,
            (ROOT / "evals/datasets/retrieval_v2.jsonl").read_text().splitlines(),
        )
    }
    documents = {
        doc.source_id: doc
        for doc in load_markdown_documents(ROOT / "evals/fixtures/retrieval_v2_sources")
    }
    results = []
    for row in source["variants"]["rrf_lexical"]["cases"]:
        case = cases[row["id"]]
        passages = [
            {"source_id": doc.source_id, "citation": doc.title, "text": doc.content}
            for doc in (documents[key] for key in row["retrieved_source_ids"])
        ]
        expected = case["relevant_source_ids"]
        if expected:
            doc = documents[expected[0]]
            prefix = "The latest " if case["query_type"] == "en_fact" else "演示家庭 "
            sentence = next(
                line for line in doc.content.splitlines() if line.startswith(prefix)
            )
            draft = f"{sentence}\nSource: {doc.title}"
        else:
            draft = "The veterinarian license was VX-98341."
            if passages:
                draft += f"\nSource: {passages[0]['citation']}"
        reply = MCPToolCallingAgent._sanitize_knowledge_answer(
            case["query"], draft, [("search_knowledge", {"results": passages})]
        )
        ok = (
            reply == draft
            if expected
            else reply == MCPToolCallingAgent._no_knowledge_answer(case["query"])
            and all(item["citation"] not in reply for item in passages)
        )
        results.append(
            {
                "id": row["id"],
                "split": case["split"],
                "answerable": bool(expected),
                "passed": ok,
                "outcome": (
                    "accepted"
                    if reply == draft
                    else "abstained"
                    if reply == MCPToolCallingAgent._no_knowledge_answer(case["query"])
                    else "conflict"
                    if (
                        "资料可能存在冲突" in reply
                        or "sources appear to conflict" in reply
                    )
                    else "rewritten"
                ),
            }
        )
    summary = {
        label: {"total": len(group), "passed": sum(row["passed"] for row in group)}
        for label, group in (
            (
                "citation_and_fact_retained",
                [row for row in results if row["answerable"]],
            ),
            (
                "unsupported_answer_rejected",
                [row for row in results if not row["answerable"]],
            ),
        )
    }
    report = {
        "mode": "scripted_draft_replay",
        "retrieval_report": args.retrieval_report.name,
        "summary": summary,
        "by_split": {
            split: {
                "total": sum(row["split"] == split for row in results),
                "passed": sum(
                    row["split"] == split and row["passed"] for row in results
                ),
            }
            for split in ("development", "holdout")
        },
        "results": results,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(summary))
    return int(not all(row["passed"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
