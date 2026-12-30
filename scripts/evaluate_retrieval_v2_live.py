"""Measure live generation and citation selection over frozen synthetic retrieval."""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.retrieval import load_markdown_documents
from backend.app.services.mcp_agent import MCPToolCallingAgent
from scripts.benchmark_agent_api import ProviderUsage
from scripts.evaluate_live_agent import ModelRequestPacer, pace_agent, write_report
from scripts.isolated_model_fixture import select_benchmark_model


def score(case, documents, retrieved, answer):
    expected = set(case["relevant_source_ids"])
    citations = answer.get("source_ids")
    reply = answer.get("answer")
    if (
        not isinstance(reply, str)
        or not isinstance(citations, list)
        or not all(isinstance(source, str) for source in citations)
    ):
        raise ValueError("Invalid answer or source_ids")
    if not expected:
        return {"correct_refusal": reply.strip() == "UNSUPPORTED" and not citations}
    evidence_prefix = "The latest " if case["query_type"] == "en_fact" else "演示家庭 "
    evidence = {
        line.strip()
        for source_id in expected
        for line in documents[source_id].content.splitlines()
        if line.startswith(evidence_prefix)
    }
    return {
        "correct_citations": set(citations) == expected
        and expected.issubset(retrieved),
        "correct_evidence_quote": reply.strip() in evidence,
    }


async def evaluate(args):
    dataset = ROOT / "evals/datasets/retrieval_v2.jsonl"
    cases = [json.loads(line) for line in dataset.read_text().splitlines()]
    cases = [
        case for case in cases if args.split == "all" or case["split"] == args.split
    ]
    ranking = json.loads(args.retrieval_report.read_bytes())["variants"]["rrf_lexical"][
        "cases"
    ]
    retrieved = {row["id"]: row["retrieved_source_ids"] for row in ranking}
    documents = {
        doc.source_id: doc
        for doc in load_markdown_documents(ROOT / "evals/fixtures/retrieval_v2_sources")
    }
    protocol = (
        "Use only the supplied evidence. Return one JSON object with keys answer "
        "and source_ids. For answerable questions quote the complete sentence "
        "stating the latest value and cite its source ID. Match the question's "
        "language. If no passage establishes the answer for the requested household, "
        'return {"answer":"UNSUPPORTED","source_ids":[]}.'
    )
    fingerprint = sha256(
        dataset.read_bytes()
        + args.retrieval_report.read_bytes()
        + Path(__file__).read_bytes()
        + args.split.encode()
        + json.dumps(
            {key: doc.content for key, doc in documents.items()}, sort_keys=True
        ).encode()
    ).hexdigest()
    with select_benchmark_model(args.profile), ProviderUsage().capture() as usage:
        agent = MCPToolCallingAgent(checkpointing=False)
        if not agent._model_is_configured():
            raise SystemExit("Configure a benchmark model before live evaluation.")
        pace_agent(agent, ModelRequestPacer(args.model_rpm))
        identity = {"fingerprint": fingerprint, "release": agent.release_manifest()}
        retained = {}
        if args.resume and args.report.exists():
            prior = json.loads(args.report.read_bytes())
            if any(prior.get(key) != value for key, value in identity.items()):
                raise SystemExit(
                    "Saved report uses a different evaluation or model release."
                )
            retained = {row["id"]: row for row in prior["results"] if "checks" in row}
        report = {**identity, "planned": len(cases), "results": list(retained.values())}
        pending = [case for case in cases if case["id"] not in retained]
        for case in pending[: args.max_cases]:
            case_id = case["id"]
            passages = {key: documents[key].content for key in retrieved[case_id]}
            row = {"id": case_id, "answerable": bool(case["relevant_source_ids"])}
            try:
                response = await agent._model_completion_attempt(
                    [
                        {"role": "system", "content": protocol},
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "question": case["query"],
                                    "passages": passages,
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                    request_id=f"retrieval-v2-{case_id}",
                )
                reply = agent._assistant_message(response)["content"].strip()
                if reply.startswith("```json") and reply.endswith("```"):
                    reply = reply[len("```json") : -3].strip()
                answer = json.loads(reply)
                if not isinstance(answer, dict):
                    raise ValueError("Response must be a JSON object")
                checks = score(case, documents, passages, answer)
                row.update(
                    checks=checks, status="passed" if all(checks.values()) else "failed"
                )
            except (ValueError, TypeError, AttributeError) as exc:
                row.update(status="failed", checks={}, error=type(exc).__name__)
            except Exception as exc:
                row.update(status="error", error=type(exc).__name__)
            report["results"].append(row)
            if any(call.get("provider_http_status") == 429 for call in usage.calls):
                report["stopped_reason"] = "provider_rate_limited"
            report["status_counts"] = dict(
                Counter(item["status"] for item in report["results"])
            )
            report["metrics"] = {
                key: {
                    "passed": sum(
                        row.get("checks", {}).get(key, False)
                        for row in report["results"]
                    ),
                    "evaluated": sum(
                        row["answerable"] == answerable and "checks" in row
                        for row in report["results"]
                    ),
                }
                for key, answerable in (
                    ("correct_citations", True),
                    ("correct_evidence_quote", True),
                    ("correct_refusal", False),
                )
            }
            report["provider_usage_current_session"] = usage.report(None, 0)
            write_report(report, args.report)
            if report.get("stopped_reason"):
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--retrieval-report",
        type=Path,
        default=ROOT / "evals/reports/retrieval_v2_local_vector_matrix.json",
    )
    parser.add_argument("--model-rpm", type=int, default=6)
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--profile")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--split", choices=("all", "development", "holdout"), default="development"
    )
    args = parser.parse_args()
    if args.model_rpm < 1 or (args.max_cases is not None and args.max_cases < 1):
        parser.error("Request limits must be positive.")
    load_dotenv(ROOT / ".env")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(evaluate(args))


if __name__ == "__main__":
    main()
