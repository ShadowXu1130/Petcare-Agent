#!/usr/bin/env python3
"""Benchmark the authenticated Agent API with deterministic local dependencies.

The benchmark exercises the real FastAPI route, bounded LangGraph Supervisor/ReAct
workflow, durable SQLite checkpoints, and conversation persistence. Model responses
and MCP results are scripted so the result measures application orchestration rather
than external provider or network latency.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import platform
import sys
import tempfile
from collections import Counter, defaultdict
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from statistics import median
from typing import Any
from unittest.mock import patch

import httpx
from fastapi import FastAPI

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.api.v1.routes import agent as agent_routes
from backend.app.db import database
from backend.app.services.mcp_agent import MCPToolCallingAgent

HOUSEHOLD_ID = "default"
HOUSEHOLD_KEY = "benchmark-household-key"
TOOL_MESSAGE = "列出这个家庭已经登记的宠物。"
DIRECT_MESSAGE = "你好，请简短回复。"


class ProviderUsage(logging.Handler):
    def __init__(self):
        super().__init__()
        self.calls: list[dict] = []
        self.failovers = 0
        self.downstream: Counter = Counter()

    def emit(self, record):
        try:
            event = json.loads(record.getMessage())
        except ValueError:
            return
        if event.get("event") == "agent_model_call":
            self.calls.append(event)
        elif event.get("event") == "agent_model_failover":
            self.failovers += 1
        elif event.get("event") == "dependency_attempt":
            self.downstream[event["service"], event["status"]] += 1

    @contextmanager
    def capture(self):
        loggers = [
            logging.getLogger(name)
            for name in (
                "backend.app.services.mcp_agent",
                "backend.app.observability.traffic",
            )
        ]
        levels = [logger.level for logger in loggers]
        for logger in loggers:
            logger.addHandler(self)
            logger.setLevel(logging.INFO)
        try:
            yield self
        finally:
            for logger, level in zip(loggers, levels, strict=True):
                logger.removeHandler(self)
                logger.setLevel(level)

    def report(self, prices: list[float] | None, successful: int) -> dict:
        reported = [
            row
            for row in self.calls
            if all(
                type(row.get(key)) is int for key in ("input_tokens", "output_tokens")
            )
        ]
        used_input = sum(row["input_tokens"] for row in reported)
        used_output = sum(row["output_tokens"] for row in reported)
        complete = (
            bool(reported)
            and self.failovers == 0
            and len(reported) == len(self.calls)
            and all(
                row.get("status") == "ok" and not row.get("backup_model_profile")
                for row in self.calls
            )
        )
        reported_cost = (
            (used_input * prices[0] + used_output * prices[1]) / 1_000_000
            if reported and self.failovers == 0 and prices is not None
            else None
        )
        value = reported_cost if complete else None
        error_by_profile = defaultdict(list)
        if not self.failovers:
            for row in self.calls:
                if type(error := row.get("estimated_input_error_tokens")) is int:
                    profile = row.get("model_profile") or row.get("model") or "default"
                    error_by_profile[profile].append(error)
        return {
            "calls_observed": len(self.calls),
            "model_errors": dict(
                Counter(
                    str(row.get("provider_http_status") or row.get("error_category"))
                    for row in self.calls
                    if row.get("status") == "error"
                )
            ),
            "calls_with_provider_tokens": len(reported),
            "provider_limits": dict(
                Counter(
                    row["provider_limit"]
                    for row in self.calls
                    if row.get("provider_limit")
                )
            ),
            "provider_failovers": self.failovers,
            "reported_input_tokens": used_input,
            "reported_output_tokens": used_output,
            "complete_usage": complete,
            "estimated_model_cost_usd": value,
            "reported_token_cost_estimate_usd": reported_cost,
            "estimated_model_cost_per_success_usd": value / successful
            if value is not None and successful
            else None,
            "input_token_calibration": {
                profile: {
                    "samples": len(errors),
                    "median_bias_tokens": median(errors),
                    "p95_absolute_error_tokens": nearest_rank(
                        [abs(error) for error in errors], 95
                    ),
                }
                for profile, errors in error_by_profile.items()
            },
            "observed_in_process_dependency_attempts": [
                {"service": service, "status": status, "attempts": count}
                for (service, status), count in sorted(self.downstream.items())
            ],
        }


def nearest_rank(values: list[float], percentile: float) -> float:
    """Return a nearest-rank percentile for a non-empty sample."""

    if not values:
        raise ValueError("percentile requires at least one value")
    if not 0 < percentile <= 100:
        raise ValueError("percentile must be in (0, 100]")
    ordered = sorted(values)
    index = max(0, math.ceil(percentile / 100 * len(ordered)) - 1)
    return ordered[index]


def workload_message(index: int) -> str:
    """Use a stable 75% one-tool / 25% direct-answer workload mix."""

    return DIRECT_MESSAGE if index % 4 == 3 else TOOL_MESSAGE


def completion(message: dict[str, Any]) -> dict[str, Any]:
    return {"choices": [{"message": message}]}


class SyntheticMCPClient:
    """Return a fixed tool schema/result and count actual executions."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._tool_calls = 0

    async def list_tools(self, *, api_key: str) -> dict[str, Any]:
        del api_key
        return {
            "tools": [
                {
                    "name": "list_pets",
                    "description": "List pets in the current household.",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ]
        }

    async def call_tool(
        self, *, api_key: str, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        del api_key, arguments
        if name != "list_pets":
            raise RuntimeError(f"Unexpected benchmark tool: {name}")
        with self._lock:
            self._tool_calls += 1
        return {
            "isError": False,
            "structuredContent": {
                "result": {
                    "pets": [
                        {
                            "id": "synthetic-pet-1",
                            "name": "DouDou",
                            "species": "cat",
                        }
                    ]
                }
            },
        }

    def reset(self) -> None:
        with self._lock:
            self._tool_calls = 0

    def count(self) -> int:
        with self._lock:
            return self._tool_calls


class ScriptedBenchmarkAgent(MCPToolCallingAgent):
    """Drive the production graph without an external model provider."""

    def __init__(self, mcp_client: SyntheticMCPClient) -> None:
        super().__init__(
            mcp_client=mcp_client,
            base_url="https://benchmark.invalid/v1",
            model="scripted-benchmark-model",
            api_key="scripted-benchmark-key",
            checkpointing=True,
        )

    async def _chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        del tools, tool_choice
        if any(item.get("role") == "tool" for item in messages):
            return completion(
                {
                    "role": "assistant",
                    "content": "已找到 1 只宠物：DouDou（猫）。",
                }
            )
        user_message = next(
            item["content"] for item in reversed(messages) if item.get("role") == "user"
        )
        if messages[0]["content"].startswith("Route this PetCare request."):
            route = "direct" if user_message == DIRECT_MESSAGE else "household"
            return completion(
                {
                    "role": "assistant",
                    "content": json.dumps({"route": route, "reason": "benchmark"}),
                }
            )
        if user_message == DIRECT_MESSAGE:
            return completion({"role": "assistant", "content": "你好！"})
        return completion(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "benchmark-list-pets",
                        "type": "function",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                ],
            }
        )

    async def _stream_chat_completion(self, messages):
        yield "已找到 1 只宠物：DouDou（猫）。"


async def execute_batch(
    client: httpx.AsyncClient,
    *,
    requests: int,
    concurrency: int,
    streaming: bool = False,
) -> tuple[list[float], list[str], float]:
    semaphore = asyncio.Semaphore(concurrency)

    async def send(index: int) -> tuple[float, str | None]:
        async with semaphore:
            started = time.perf_counter()
            try:
                response = await client.post(
                    "/api/v1/agent/chat/stream" if streaming else "/api/v1/agent/chat",
                    headers={"X-API-Key": HOUSEHOLD_KEY},
                    json={"message": workload_message(index)},
                )
                latency_ms = (time.perf_counter() - started) * 1000
                if response.status_code != 200:
                    return (
                        latency_ms,
                        f"HTTP {response.status_code}: {response.text[:160]}",
                    )
                if streaming:
                    for frame in response.text.split("\n\n"):
                        if "event: error\n" in frame:
                            payload = next(
                                (
                                    line[6:]
                                    for line in frame.splitlines()
                                    if line.startswith("data: ")
                                ),
                                "{}",
                            )
                            code = json.loads(payload).get("code", "unknown")
                            return latency_ms, f"SSE terminal error: {code}"
                delivered = (
                    "event: token\n" in response.text
                    and "event: done\n" in response.text
                    and "event: error\n" not in response.text
                    if streaming
                    else bool(response.json().get("reply"))
                )
                if not delivered or not response.headers.get("x-request-id"):
                    return latency_ms, "Response omitted reply or X-Request-ID"
                return latency_ms, None
            except (
                Exception
            ) as exc:  # Keep the run reportable instead of aborting early.
                return (time.perf_counter() - started) * 1000, repr(exc)

    started = time.perf_counter()
    results = await asyncio.gather(*(send(index) for index in range(requests)))
    wall_seconds = time.perf_counter() - started
    return (
        [latency for latency, _ in results],
        [error for _, error in results if error is not None],
        wall_seconds,
    )


def summarize_trial(
    latencies: list[float],
    errors: list[str],
    wall_seconds: float,
    tool_calls: int,
) -> dict[str, Any]:
    attempted = len(latencies)
    return {
        "requests": attempted,
        "successful_requests": attempted - len(errors),
        "errors": len(errors),
        "error_rate": round(len(errors) / attempted, 6),
        "p50_ms": round(nearest_rank(latencies, 50), 2),
        "p95_ms": round(nearest_rank(latencies, 95), 2),
        "throughput_rps": round(attempted / wall_seconds, 2),
        "avg_tool_calls_per_request": round(tool_calls / attempted, 4),
        "tool_calls": tool_calls,
        "wall_seconds": round(wall_seconds, 4),
        "error_samples": errors[:3],
    }


async def benchmark(
    *,
    requests: int,
    concurrency: int,
    warmup: int,
    runs: int,
    streaming: bool = False,
    live_model: bool = False,
    prices: list[float] | None = None,
) -> dict[str, Any]:
    mcp_client = SyntheticMCPClient()
    benchmark_agent = (
        MCPToolCallingAgent(
            mcp_client=mcp_client, checkpointing=True, timeout_seconds=20
        )
        if live_model
        else ScriptedBenchmarkAgent(mcp_client)
    )
    if live_model and not benchmark_agent._model_is_configured():
        raise ValueError("The benchmark requires a configured model endpoint.")
    usage = ProviderUsage()
    household_config = json.dumps(
        [{"id": HOUSEHOLD_ID, "name": "Benchmark", "api_key": HOUSEHOLD_KEY}]
    )

    with tempfile.TemporaryDirectory(prefix="petcare-agent-benchmark-") as root:
        database_path = Path(root) / "benchmark.db"
        with (
            patch.object(database, "DATABASE_PATH", database_path),
            patch.object(database, "DATA_DIRECTORY", Path(root)),
            patch.object(agent_routes, "agent", benchmark_agent),
            usage.capture(),
            patch.dict(
                os.environ,
                {
                    "PETCARE_DATABASE_BACKEND": "sqlite",
                    "PETCARE_HOUSEHOLDS_JSON": household_config,
                    "PETCARE_REMINDER_WORKER_MODE": "disabled",
                },
            ),
        ):
            database.initialize_database()
            app = FastAPI()
            app.include_router(agent_routes.router, prefix="/api/v1/agent")
            first_token_latencies: list[float] = []

            async def timed_app(scope, receive, send):
                started_at = time.perf_counter()
                saw_token = False

                async def observe(event):
                    nonlocal saw_token
                    if not saw_token and b"event: token\n" in event.get("body", b""):
                        saw_token = True
                        first_token_latencies.append(
                            (time.perf_counter() - started_at) * 1000
                        )
                    await send(event)

                await app(scope, receive, observe)

            transport = httpx.ASGITransport(app=timed_app if streaming else app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://benchmark.local"
            ) as client:
                if warmup:
                    await execute_batch(
                        client,
                        requests=warmup,
                        concurrency=min(concurrency, warmup),
                        streaming=streaming,
                    )
                    first_token_latencies.clear()
                    usage.calls.clear()
                    usage.failovers = 0
                    usage.downstream.clear()
                trials = []
                all_latencies: list[float] = []
                total_errors = 0
                total_wall_seconds = 0.0
                total_tool_calls = 0
                for _ in range(runs):
                    mcp_client.reset()
                    latencies, errors, wall_seconds = await execute_batch(
                        client,
                        requests=requests,
                        concurrency=concurrency,
                        streaming=streaming,
                    )
                    tool_calls = mcp_client.count()
                    trials.append(
                        summarize_trial(latencies, errors, wall_seconds, tool_calls)
                    )
                    all_latencies.extend(latencies)
                    total_errors += len(errors)
                    total_wall_seconds += wall_seconds
                    total_tool_calls += tool_calls

    total_requests = requests * runs
    return {
        "benchmark": "agent_api_orchestration_v1",
        "scope": {
            "endpoint": "POST /api/v1/agent/chat/stream"
            if streaming
            else "POST /api/v1/agent/chat",
            "transport": "in_process_asgi",
            "database": "isolated_sqlite",
            "checkpointing": "durable_sqlalchemy",
            "model": "configured_provider_synthetic_workload"
            if live_model
            else "scripted_no_network",
            "mcp": "synthetic_no_network",
            "workload": "75% one-tool requests, 25% direct answers",
            "tool_call_definition": "MCP tool executions; list_tools discovery excluded",
        },
        "configuration": {
            "requests_per_run": requests,
            "runs": runs,
            "warmup_requests": warmup,
            "concurrency": concurrency,
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
        },
        "aggregate": {
            "requests": total_requests,
            "successful_requests": total_requests - total_errors,
            "errors": total_errors,
            "error_rate": round(total_errors / total_requests, 6),
            "p50_ms": round(nearest_rank(all_latencies, 50), 2),
            "p95_ms": round(nearest_rank(all_latencies, 95), 2),
            "throughput_rps": round(total_requests / total_wall_seconds, 2),
            "avg_tool_calls_per_request": round(total_tool_calls / total_requests, 4),
            "tool_calls": total_tool_calls,
            "wall_seconds": round(total_wall_seconds, 4),
            **(
                {"provider_usage": usage.report(prices, total_requests - total_errors)}
                if live_model
                else {}
            ),
            **(
                {
                    "ttft_sample_count": len(first_token_latencies),
                    "ttft_p50_ms": round(nearest_rank(first_token_latencies, 50), 2)
                    if first_token_latencies
                    else None,
                    "ttft_p95_ms": round(nearest_rank(first_token_latencies, 95), 2)
                    if first_token_latencies
                    else None,
                    "ttft_boundary": "first_text_event_emitted_by_asgi",
                }
                if streaming
                else {}
            ),
        },
        "trials": trials,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--live-model", action="store_true")
    parser.add_argument(
        "--model-prices", type=float, nargs=2, metavar=("INPUT", "OUTPUT")
    )
    parser.add_argument("--max-error-rate", type=float, default=0.0)
    parser.add_argument("--max-p95-ms", type=float)
    parser.add_argument("--min-throughput-rps", type=float)
    args = parser.parse_args()
    for name in ("requests", "concurrency", "runs"):
        if getattr(args, name) < 1:
            parser.error(f"--{name.replace('_', '-')} must be positive")
    if args.warmup < 0:
        parser.error("--warmup cannot be negative")
    if not 0 <= args.max_error_rate <= 1:
        parser.error("--max-error-rate must be between 0 and 1")
    if args.model_prices and not all(
        math.isfinite(price) and price >= 0 for price in args.model_prices
    ):
        parser.error(
            "--model-prices requires finite nonnegative USD prices per million tokens"
        )
    return args


def main() -> int:
    args = parse_args()
    report = asyncio.run(
        benchmark(
            requests=args.requests,
            concurrency=args.concurrency,
            warmup=args.warmup,
            runs=args.runs,
            streaming=args.stream,
            live_model=args.live_model,
            prices=args.model_prices,
        )
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")

    aggregate = report["aggregate"]
    failed = aggregate["error_rate"] > args.max_error_rate
    failed = failed or (
        args.max_p95_ms is not None and aggregate["p95_ms"] > args.max_p95_ms
    )
    failed = failed or (
        args.min_throughput_rps is not None
        and aggregate["throughput_rps"] < args.min_throughput_rps
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
