import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from backend.app.services.mcp_agent import MCPToolCallingAgent, ModelTransportError
from scripts.benchmark_agent_api import ProviderUsage, nearest_rank, workload_message
from scripts.evaluate_live_agent import (
    ModelRequestPacer,
    PacedModelAdapter,
    assertions,
    evaluate,
    prepare_resume,
)
from scripts.isolated_model_fixture import select_benchmark_model


class AgentAPIBenchmarkTests(unittest.TestCase):
    def test_english_abstention_with_no_source_passes_the_missing_contract(self):
        checks = assertions(
            "missing",
            {
                "reply": MCPToolCallingAgent._no_knowledge_answer(
                    "What was the brand?"
                ),
                "selected_tools": ["search_knowledge"],
            },
        )
        self.assertTrue(all(checks.values()), checks)

    def test_model_pacing_is_shared_by_primary_backup_and_stream(self):
        current = 100.0
        starts = []

        async def sleep(delay):
            nonlocal current
            current += delay

        class Adapter:
            async def complete(self, messages, **kwargs):
                starts.append(current)
                return {"response": True}

            async def stream(self, messages):
                starts.append(current)
                yield "reply"

        async def run():
            pacer = ModelRequestPacer(10)
            primary = PacedModelAdapter(Adapter(), pacer)
            backup = PacedModelAdapter(Adapter(), pacer)
            await primary.complete([])
            await backup.complete([])
            self.assertEqual([item async for item in primary.stream([])], ["reply"])

        with (
            patch(
                "scripts.evaluate_live_agent.perf_counter", side_effect=lambda: current
            ),
            patch("scripts.evaluate_live_agent.asyncio.sleep", side_effect=sleep),
        ):
            asyncio.run(run())
        self.assertEqual(starts, [100.0, 106.0, 112.0])

    def test_explicit_benchmark_profile_is_pinned_and_restores_environment(self):
        settings = {
            "AGENT_ACTIVE_MODEL_PROFILE": "primary",
            "AGENT_BACKUP_MODEL_PROFILE": "backup",
        }
        with patch.dict(os.environ, settings), select_benchmark_model(None):
            with select_benchmark_model("candidate"):
                self.assertEqual(os.environ["AGENT_ACTIVE_MODEL_PROFILE"], "candidate")
                self.assertEqual(os.environ["AGENT_BACKUP_MODEL_PROFILE"], "")
            for name, value in settings.items():
                self.assertEqual(os.environ[name], value)

    def test_nearest_rank_percentiles(self) -> None:
        values = [5.0, 1.0, 4.0, 2.0, 3.0]

        self.assertEqual(nearest_rank(values, 50), 3.0)
        self.assertEqual(nearest_rank(values, 95), 5.0)

    def test_workload_has_stable_three_to_one_tool_mix(self) -> None:
        messages = [workload_message(index) for index in range(8)]

        self.assertEqual(messages.count("列出这个家庭已经登记的宠物。"), 6)
        self.assertEqual(messages.count("你好，请简短回复。"), 2)

    def test_cost_report_keeps_reported_tokens_separate_from_full_cost(self):
        usage = ProviderUsage()
        usage.calls = [
            {"status": "ok", "input_tokens": 1_000, "output_tokens": 500},
            {"status": "error", "provider_http_status": 429},
        ]
        report = usage.report([1, 2], successful=1)
        self.assertEqual(report["reported_token_cost_estimate_usd"], 0.002)
        self.assertIsNone(report["estimated_model_cost_usd"])
        self.assertIsNone(report["estimated_model_cost_per_success_usd"])

    def test_live_benchmark_stops_dispatching_after_provider_rate_limit(self):
        calls = 0

        async def limited(*args, **kwargs):
            nonlocal calls
            calls += 1
            response = httpx.Response(
                429, request=httpx.Request("POST", "https://model.example/v1")
            )
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ModelTransportError("Synthetic rate limit") from exc

        report = {"planned": 2, "results": []}
        cases = [
            (1, "conversation", "direct", "你好"),
            (2, "conversation", "direct", "你好"),
        ]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"MODEL_API_KEY": "fixture-benchmark-key"}),
            patch.object(MCPToolCallingAgent, "_chat_completion", limited),
        ):
            asyncio.run(
                evaluate(
                    cases,
                    1,
                    report,
                    Path(directory) / "report.json",
                    stop_on_rate_limit=True,
                )
            )
        self.assertEqual(calls, 1)
        self.assertEqual(report["attempted"], 1)
        self.assertEqual(report["summary"], {"error": 1, "skipped": 1})
        self.assertEqual(report["stopped_reason"], "provider_rate_limited")

    def test_resume_reuses_quality_results_and_retries_limited_and_skipped_cases(self):
        cases = [(index, "conversation", "direct", "你好") for index in (1, 2, 3)]
        plan = {
            "case_ids": [1, 2, 3],
            "dataset_sha256": "fixture",
            "runtime_sha256": "release-files",
            "planned": 3,
            "results": [],
        }
        calls = 0

        async def complete(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                response = httpx.Response(
                    429, request=httpx.Request("POST", "https://model.example/v1")
                )
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    raise ModelTransportError("Synthetic rate limit") from exc
            return {
                "choices": [{"message": {"role": "assistant", "content": "你好！"}}]
            }

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, {"MODEL_API_KEY": "fixture-benchmark-key"}),
            patch.object(MCPToolCallingAgent, "_chat_completion", complete),
        ):
            path = Path(directory) / "report.json"
            first = {**plan, "results": []}
            asyncio.run(evaluate(cases, 1, first, path, stop_on_rate_limit=True))
            resumed, pending = prepare_resume(first, plan)
            self.assertEqual(pending, {2, 3})
            self.assertEqual(resumed["results"], [first["results"][0]])
            with patch.object(
                MCPToolCallingAgent,
                "release_manifest",
                return_value={"model": "changed"},
            ):
                with self.assertRaisesRegex(ValueError, "model release changed"):
                    asyncio.run(evaluate(cases[1:], 1, resumed, path))
            asyncio.run(evaluate(cases[1:], 1, resumed, path, stop_on_rate_limit=True))
        self.assertEqual(calls, 4)
        self.assertEqual(resumed["summary"], {"passed": 3})
        self.assertEqual(resumed["attempted"], 3)
        self.assertEqual(resumed["attempted_this_session"], 2)
        self.assertEqual(
            resumed["prior_sessions"][0]["provider_usage"]["model_errors"], {"429": 1}
        )


if __name__ == "__main__":
    unittest.main()
