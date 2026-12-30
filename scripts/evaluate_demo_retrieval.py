"""Evaluate bilingual demo knowledge retrieval and citation grounding offline."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DATASET = PROJECT_ROOT / "evals" / "datasets" / "demo_retrieval_v1.jsonl"
DEMO_API_KEY = "offline-demo-evaluation-key-1234567890"


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON") from exc
        if not isinstance(case, dict):
            raise ValueError(f"{path}:{line_number}: case must be a JSON object")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen_ids:
            raise ValueError(f"{path}:{line_number}: id must be non-empty and unique")
        if case.get("language") not in {"zh", "en"}:
            raise ValueError(f"{path}:{line_number}: language must be 'zh' or 'en'")
        if not isinstance(case.get("message"), str) or not case["message"].strip():
            raise ValueError(f"{path}:{line_number}: message must be non-empty")
        if not isinstance(case.get("tool_arguments"), dict):
            raise ValueError(f"{path}:{line_number}: tool_arguments must be an object")
        expected = case.get("expected")
        if not isinstance(expected, dict) or not isinstance(
            expected.get("source_ids"), list
        ):
            raise ValueError(f"{path}:{line_number}: expected source_ids are required")
        if not isinstance(case.get("offline_reply"), str):
            raise ValueError(f"{path}:{line_number}: offline_reply is required")
        seen_ids.add(case_id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: dataset contains no cases")
    return cases


class RecordingMCPClient:
    """Record selected MCP calls while delegating to the real local stdio client."""

    def __init__(self, delegate: Any) -> None:
        self.delegate = delegate
        self.calls: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []

    async def list_tools(self, *, api_key: str) -> dict[str, Any]:
        return await self.delegate.list_tools(api_key=api_key)

    async def call_tool(
        self,
        *,
        api_key: str,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        self.calls.append({"name": name, "arguments": arguments})
        result = await self.delegate.call_tool(
            api_key=api_key,
            name=name,
            arguments=arguments,
        )
        self.results.append(result)
        return result


class ScriptedDemoAgent:
    """Use deterministic model completions around the real MCP read tool."""

    def __init__(self, *, client: RecordingMCPClient, case: dict[str, Any]) -> None:
        from backend.app.services.mcp_agent import MCPToolCallingAgent

        expected_tool = case["expected"]["tool_name"]
        tool_call = {
            "id": f"call-{case['id']}",
            "type": "function",
            "function": {
                "name": expected_tool,
                "arguments": json.dumps(case["tool_arguments"], ensure_ascii=False),
            },
        }
        responses = [
            {
                "choices": [
                    {"message": {"role": "assistant", "tool_calls": [tool_call]}}
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": case["offline_reply"],
                        }
                    }
                ]
            },
        ]

        class _Agent(MCPToolCallingAgent):
            def __init__(self) -> None:
                super().__init__(
                    mcp_client=client,
                    api_key="offline-evaluation",
                    checkpointing=False,
                )
                self.responses = list(responses)
                self.completions: list[dict[str, Any]] = []

            async def _chat_completion(
                self,
                messages: list[dict[str, Any]],
                *,
                tools: list[dict[str, Any]] | None = None,
                tool_choice: str | None = None,
            ) -> dict[str, Any]:
                if messages[0]["content"].startswith("Route this PetCare request."):
                    return {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(
                                        {
                                            "route": "knowledge",
                                            "reason": "demo_retrieval",
                                        }
                                    ),
                                }
                            }
                        ]
                    }
                self.completions.append(
                    {
                        "messages": messages.copy(),
                        "tools": tools or [],
                        "tool_choice": tool_choice,
                    }
                )
                return self.responses.pop(0)

        self.agent = _Agent()


def _tool_result_source_ids(tool_result: Any) -> list[str]:
    if not isinstance(tool_result, dict):
        return []
    results = tool_result.get("results")
    if not isinstance(results, list):
        return []
    return sorted(
        {
            item["source_id"]
            for item in results
            if isinstance(item, dict) and isinstance(item.get("source_id"), str)
        }
    )


async def _evaluate_case(
    case: dict[str, Any], *, client: RecordingMCPClient
) -> dict[str, Any]:
    from backend.app.agent.skill_registry import SKILL_TOOLS
    from backend.app.agent.tool_observation import tool_feedback_observation
    from backend.app.services.mcp_agent import MCPToolCallingAgent

    scripted = ScriptedDemoAgent(client=client, case=case)
    run_id = f"offline-{case['id']}"
    response = await scripted.agent.answer(
        case["message"],
        household_api_key=DEMO_API_KEY,
        request_id=run_id,
    )
    expected = case["expected"]
    expected_tool = expected["tool_name"]
    calls_for_case = client.calls[:]
    results_for_case = client.results[:]
    tool_result = (
        MCPToolCallingAgent._tool_result(results_for_case[-1])
        if results_for_case
        else None
    )
    actual_source_ids = _tool_result_source_ids(tool_result)
    retrieved_results = (
        tool_result.get("results", []) if isinstance(tool_result, dict) else []
    )
    retrieved_text = "\n".join(
        item.get("text", "")
        for item in retrieved_results
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    )
    sources = MCPToolCallingAgent._knowledge_citations([(expected_tool, tool_result)])
    actual_citations = [source["citation"] for source in sources]
    selected_call_names = [call["name"] for call in calls_for_case]
    actual_tool_arguments = calls_for_case[0]["arguments"] if calls_for_case else {}
    first_completion = (
        scripted.agent.completions[0] if scripted.agent.completions else {}
    )
    model_tools = {
        item["function"]["name"] for item in first_completion.get("tools", [])
    }
    tool_messages = [
        message
        for message in (
            scripted.agent.completions[-1]["messages"]
            if scripted.agent.completions
            else []
        )
        if message.get("role") == "tool"
    ]
    delivered_source_ids: list[str] = []
    if tool_messages:
        delivered_source_ids = _tool_result_source_ids(
            tool_feedback_observation(tool_messages[-1]["content"]).get("data")
        )

    expected_citation = expected["citation"]
    early_evidence = expected.get("early_evidence", False)
    if early_evidence:
        query_variants = actual_tool_arguments.get("query_variants", [])
        expected_arguments = (
            {k: v for k, v in actual_tool_arguments.items() if k != "query_variants"}
            == case["tool_arguments"]
            and len(query_variants) == 1
            and query_variants[0].startswith(case["message"] + " ")
            and "weight" in query_variants[0]
        )
        evidence_handoff = (
            response.get("stop_reason") == "evidence_sufficient"
            and len(scripted.agent.completions) == 1
        )
    else:
        expected_arguments = actual_tool_arguments == case["tool_arguments"]
        evidence_handoff = delivered_source_ids == expected["source_ids"]
    expected_passage_terms = expected.get("passage_terms", [])
    if expected_citation is None:
        passage_check_name = "unsupported_fact_absent_from_passage"
        passage_check_passed = bool(retrieved_text) and not any(
            term.casefold() in retrieved_text.casefold()
            for term in expected.get("unsupported_terms", [])
        )
    else:
        passage_check_name = "passage_supports_answer"
        passage_check_passed = bool(retrieved_text) and all(
            term in retrieved_text for term in expected_passage_terms
        )
    if expected_citation is None:
        citation_matches = not any(
            citation in response["reply"] for citation in actual_citations
        ) and not any(
            forbidden in response["reply"]
            for forbidden in expected.get("forbidden_answer_terms", [])
        )
    else:
        citation_matches = (
            expected_citation in actual_citations
            and expected_citation in response["reply"]
            and all(
                source.get("trust_level") == expected.get("trust_level")
                for source in sources
            )
        )
    checks = {
        "knowledge_tool_scope_respected": expected_tool in model_tools
        and model_tools
        <= {"search_knowledge", "get_knowledge_source", "list_pets"} | SKILL_TOOLS,
        "knowledge_tool_selected": response["selected_tools"] == [expected_tool]
        and selected_call_names == [expected_tool],
        "expected_search_arguments_passed": expected_arguments,
        "required_tool_choice": first_completion.get("tool_choice") == "required",
        "expected_source_retrieved": actual_source_ids == expected["source_ids"],
        "evidence_handoff_matches_expected_path": evidence_handoff,
        "citation_matches_retrieved_result": citation_matches,
        "answer_terms_present": all(
            term in response["reply"] for term in expected.get("answer_terms", [])
        ),
        "unsupported_claims_absent": not any(
            term in response["reply"]
            for term in expected.get("forbidden_answer_terms", [])
        ),
    }
    checks[passage_check_name] = passage_check_passed
    return {
        "id": case["id"],
        "language": case["language"],
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "advertised_tools": sorted(model_tools),
        "selected_tools": response["selected_tools"],
        "retrieved_source_ids": actual_source_ids,
        "retrieved_citations": actual_citations,
        "answer_citations": [
            citation for citation in actual_citations if citation in response["reply"]
        ],
    }


def evaluate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    from backend.app.db import database
    from backend.app.services.mcp_client import MCPToolClient
    from scripts import seed_demo_data

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as temporary_directory:
        root = Path(temporary_directory)
        data_directory = root / "data"
        database_path = data_directory / "petcare.db"
        household_config = json.dumps(
            [
                {
                    "id": "default",
                    "name": "Offline Demo Evaluation",
                    "api_key": DEMO_API_KEY,
                }
            ]
        )
        with (
            patch.object(seed_demo_data, "DEMO_DATA_DIRECTORY", data_directory),
            patch.object(seed_demo_data, "DEMO_DATABASE_PATH", database_path),
            patch.object(database, "DATA_DIRECTORY", data_directory),
            patch.object(database, "DATABASE_PATH", database_path),
            patch.dict(
                os.environ,
                {
                    "PETCARE_HOUSEHOLDS_JSON": household_config,
                    "KNOWLEDGE_RETRIEVER": "bm25",
                },
            ),
            patch.object(sys, "argv", ["seed_demo_data.py"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            seed_demo_data.main()
            for case in cases:
                client = RecordingMCPClient(MCPToolClient())
                try:
                    result = asyncio.run(_evaluate_case(case, client=client))
                except Exception as exc:
                    result = {
                        "id": case["id"],
                        "language": case["language"],
                        "status": "error",
                        "error_category": type(exc).__name__,
                    }
                results.append(result)

    passed = sum(result["status"] == "passed" for result in results)
    return {
        "mode": "offline_demo_retrieval",
        "model_calls": 0,
        "database": "isolated temporary demo SQLite database",
        "summary": {
            "total": len(results),
            "passed": passed,
            "failed_or_error": len(results) - passed,
            "pass_rate": round(passed / len(results), 4) if results else None,
        },
        "language_summary": {
            language: {
                "total": sum(result.get("language") == language for result in results),
                "passed": sum(
                    result.get("language") == language and result["status"] == "passed"
                    for result in results
                ),
            }
            for language in ("zh", "en")
        },
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--report", type=Path, help="Optional JSON output path.")
    args = parser.parse_args()
    try:
        cases = load_cases(args.dataset)
        report = evaluate(cases)
    except (OSError, ValueError) as exc:
        print(f"Demo retrieval evaluation could not run: {exc}", file=sys.stderr)
        return 2

    report["dataset"] = str(args.dataset.resolve())
    output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output + "\n", encoding="utf-8")
        print(f"Report written to {args.report}")
    return 0 if report["summary"]["failed_or_error"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
