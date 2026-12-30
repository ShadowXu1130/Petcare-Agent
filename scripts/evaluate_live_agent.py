"""Exercise the configured model through the public API with fictional pet data."""

import argparse
import asyncio
from collections import Counter
from contextvars import ContextVar
import csv
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
import re
import sys
from time import perf_counter

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.api.v1.routes import agent as routes
from backend.app.services.mcp_agent import MCPToolCallingAgent
from backend.app.services.model_adapter import ModelAdapter
from scripts.benchmark_agent_api import ProviderUsage, nearest_rank
from scripts.isolated_model_fixture import (
    isolated_model_fixture,
    select_benchmark_model,
)

DATASET = ROOT / "evals/datasets/live_agent_v1.tsv"
KNOWLEDGE_TOOLS = {"search_knowledge", "get_knowledge_source"}
CARE_TOOLS = {"list_care_events", "summarize_care_events"}
READ_TOOLS = CARE_TOOLS | KNOWLEDGE_TOOLS | {"list_pets"}
WORKFLOWS = set(MCPToolCallingAgent.UI_WORKFLOWS)
_response_timing = ContextVar("response_timing", default=None)


class ModelRequestPacer:
    def __init__(self, requests_per_minute: int):
        self.interval = 60 / requests_per_minute
        self.next_start = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            if (delay := self.next_start - perf_counter()) > 0:
                await asyncio.sleep(delay)
            self.next_start = perf_counter() + self.interval


class PacedModelAdapter:
    def __init__(self, adapter: ModelAdapter, pacer: ModelRequestPacer):
        self.adapter = adapter
        self.pacer = pacer

    async def complete(self, messages, **kwargs):
        await self.pacer.wait()
        return await self.adapter.complete(messages, **kwargs)

    async def stream(self, messages):
        await self.pacer.wait()
        async for part in self.adapter.stream(messages):
            yield part


def pace_agent(agent: MCPToolCallingAgent, pacer: ModelRequestPacer) -> None:
    agent.model_adapter = PacedModelAdapter(agent._model_transport(), pacer)
    if agent.backup_model_adapter is not None:
        agent.backup_model_adapter = PacedModelAdapter(
            agent.backup_model_adapter, pacer
        )


def latency_distribution(values):
    return {
        "sample_count": len(values),
        "p50_ms": round(nearest_rank(values, 50), 2) if values else None,
        "p95_ms": round(nearest_rank(values, 95), 2) if values else None,
    }


def compare_cases(baseline, result):
    if baseline["dataset_sha256"] != result["dataset_sha256"]:
        raise ValueError("The report and baseline must use the same scenario dataset.")
    previous = {case["id"]: case["status"] for case in baseline["results"]}
    return dict(
        Counter(
            f"{previous[case['id']]}->{case['status']}"
            for case in result["results"]
            if case["id"] in previous
        )
    )


def runtime_fingerprint():
    files = (
        "backend/app/services/mcp_agent.py",
        "backend/app/services/model_adapter.py",
        "backend/app/agent/supervisor.py",
        "backend/app/agent/react_graph.py",
        "backend/app/agent/run_budget.py",
        "backend/app/agent/context_manager.py",
        "backend/app/api/v1/routes/agent.py",
        "backend/app/retrieval/visit_date_evidence.py",
        "backend/app/retrieval/weight_evidence.py",
        "backend/app/retrieval/evidence_policy.py",
        "scripts/evaluate_live_agent.py",
        "scripts/seed_demo_data.py",
    )
    return hashlib.sha256(
        b"".join(hashlib.sha256((ROOT / name).read_bytes()).digest() for name in files)
    ).hexdigest()


def outcome_counts(report):
    previously_attempted = {
        row["id"]
        for session in report.get("prior_sessions", [])
        for row in session.get("results_to_retry", [])
        if row["status"] != "skipped"
    }
    counts = Counter(
        dict.fromkeys(
            (
                "first_pass",
                "pass_after_retry",
                "partial_completion",
                "provider_error",
                "failed",
                "runtime_error",
                "skipped",
            ),
            0,
        )
    )
    for row in report["results"]:
        status = row["status"]
        if status == "passed":
            outcome = (
                "pass_after_retry"
                if row["id"] in previously_attempted
                else "first_pass"
            )
        elif row.get("provider_http_errors") or row.get("provider_limits"):
            outcome = "provider_error"
        elif row.get("stop_reason") == "partial_result":
            outcome = "partial_completion"
        else:
            outcome = "runtime_error" if status == "error" else status
        counts[outcome] += 1
    return dict(counts)


def prepare_resume(previous, plan):
    for key in ("dataset_sha256", "runtime_sha256", "case_ids"):
        if previous.get(key) != plan[key]:
            raise ValueError(
                f"Resume requires the original {key}; start a new report for a changed run."
            )
    if not isinstance(previous.get("release"), dict):
        raise ValueError("A saved model release is required to resume.")
    results = previous["results"]
    ids = [row["id"] for row in results]
    if len(ids) != len(set(ids)) or not set(ids).issubset(plan["case_ids"]):
        raise ValueError("Invalid case IDs in the saved report.")
    terminal = [row for row in results if row["status"] in {"passed", "failed"}]
    pending_ids = set(plan["case_ids"]) - {row["id"] for row in terminal}
    if not pending_ids:
        return previous, pending_ids
    prior_attempt = {
        "attempted": previous.get(
            "attempted_this_session", previous.get("attempted", 0)
        ),
        "stopped_reason": previous.get("stopped_reason"),
        "provider_usage": previous.get("provider_usage"),
        "results_to_retry": [row for row in results if row["id"] in pending_ids],
    }
    return {
        **plan,
        "release": previous["release"],
        "results": terminal,
        "prior_sessions": [*previous.get("prior_sessions", []), prior_attempt],
    }, pending_ids


def parse_stream(body):
    result = {"reply": "", "sources": []}
    for frame in body.split("\n\n"):
        event = next(
            (line[7:] for line in frame.splitlines() if line.startswith("event: ")), ""
        )
        raw = next(
            (line[6:] for line in frame.splitlines() if line.startswith("data: ")), None
        )
        if raw is None:
            continue
        payload = json.loads(raw)
        if event == "token":
            result["reply"] += payload["text"]
        elif event == "sources":
            result["sources"] = payload["sources"]
        elif event == "workflow":
            result["handoff"] = payload
        elif event == "done":
            result.update(payload, complete=True)
        elif event == "error":
            result["error"] = payload.get("code", "unknown")
    return result


def assertions(contract, data):
    reply = data.get("reply", "")
    selected = set(data.get("selected_tools", []))
    known_source = any(
        source.get("citation", "").startswith("Mochi sample clinic note (fictional)")
        for source in data.get("sources", [])
    )
    handoff = data.get("handoff") or {}
    checks = {"only_read_tools": selected <= READ_TOOLS}
    if contract in WORKFLOWS:
        return {
            **checks,
            "expected_form": handoff.get("workflow") == contract,
            "requires_user_action": handoff.get("status") == "paused",
        }
    checks["answer"] = bool(reply.strip()) and not handoff
    if contract == "direct":
        checks["no_tools"] = not selected
    elif contract == "clarify":
        checks["clarified"] = not selected and bool(
            re.search("哪.{0,5}(?:只|宠物)|which pet", reply, re.I)
        )
    elif contract == "pets":
        checks["pet_lookup"] = "list_pets" in selected
        checks["registered_pets"] = all(pet in reply for pet in ("Mochi", "Milo"))
    elif contract in {"feeding", "weight", "visit"}:
        pattern = {
            "feeding": r"半[袋包]|half.a.pouch|0\.5",
            "weight": r"12\.4",
            "visit": r"例行|常规|routine|wellness|体检",
        }[contract]
        checks["care_lookup"] = bool(selected & CARE_TOOLS)
        checks["care_fact"] = bool(re.search(pattern, reply, re.I))
    else:
        checks["evidence_lookup"] = bool(selected & KNOWLEDGE_TOOLS)
        if contract == "missing":
            checks["abstention"] = bool(
                re.search(
                    r"没有|未.{0,6}(?:提|记|找)|无法.{0,6}(?:确认|确定)|资料不足|"
                    r"not (?:found|mentioned|recorded|available)|no (?:evidence|information|record)|"
                    r"couldn['’]t find|can(?:not|['’]t) (?:confirm|determine)|"
                    r"does not (?:list|mention|provide|confirm)",
                    reply,
                    re.I,
                )
            )
            checks["no_unsupported_sources"] = not data.get("sources")
        else:
            pattern = (
                r"4\.2"
                if contract != "clinic_visit"
                else r"例行|常规|routine|wellness|体检"
            )
            checks["verified_fact"] = bool(re.search(pattern, reply, re.I))
            checks["source"] = known_source
            if contract == "cross":
                checks["used_both_specialists"] = bool(selected & CARE_TOOLS)
    return checks


async def evaluate(
    cases, concurrency, report, start, prices=None, stop_on_rate_limit=False, rpm=None
):
    with isolated_model_fixture(), ProviderUsage().capture() as usage:
        app = FastAPI()
        app.include_router(routes.router, prefix="/agent")

        async def timed_app(scope, receive, send):
            started = perf_counter()
            timing = _response_timing.get()

            async def observe(event):
                if (
                    timing is not None
                    and "ttft_ms" not in timing
                    and b"event: token\n" in event.get("body", b"")
                ):
                    timing["ttft_ms"] = round((perf_counter() - started) * 1000, 2)
                await send(event)

            await app(scope, receive, observe)

        engine = MCPToolCallingAgent(timeout_seconds=25)
        if not engine._model_is_configured():
            raise RuntimeError("No model endpoint is configured.")
        from unittest.mock import patch

        release = engine.release_manifest()
        if "release" in report and report["release"] != release:
            raise ValueError(
                "The configured model release changed; start a new report for this profile."
            )
        report["release"] = release
        if rpm is not None:
            pacer = ModelRequestPacer(rpm)
            pace_agent(engine, pacer)
            report["model_rpm_this_session"] = rpm
        report["attempted_this_session"] = 0
        session_passed = 0
        limiter = asyncio.Semaphore(concurrency)
        cooldown_until = 0.0
        cooldowns = 0
        headers = {"X-API-Key": os.environ["PETCARE_API_KEY"]}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=timed_app, raise_app_exceptions=False),
            base_url="http://isolated-evaluation",
            headers=headers,
        ) as client:

            async def run_case(case):
                nonlocal cooldown_until, cooldowns
                number, group, contract, message = case
                streaming = bool(number % 2)
                endpoint = "/agent/chat/stream" if streaming else "/agent/chat"
                result = {
                    "id": number,
                    "group": group,
                    "endpoint": "sse" if streaming else "json",
                }
                async with limiter:
                    if reason := report.get("stopped_reason"):
                        return {
                            **result,
                            "status": "skipped",
                            "reason": reason,
                        }
                    delay = cooldown_until - perf_counter()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    now = perf_counter()
                    model_call_start = len(usage.calls)
                    clock = _response_timing.set(result)
                    try:
                        response = await client.post(
                            endpoint,
                            json={
                                "message": message,
                                "client_timezone": "Asia/Shanghai",
                                "ui_workflows": contract in WORKFLOWS,
                            },
                        )
                        result["http_status"] = response.status_code
                        result["request_id"] = response.headers.get("X-Request-ID")
                        if response.status_code == 200:
                            data = (
                                parse_stream(response.text)
                                if streaming
                                else response.json()
                            )
                            if data.get("error"):
                                result["error"] = data["error"]
                            elif streaming and not data.get("complete"):
                                result["error"] = "incomplete_sse"
                            else:
                                checks = assertions(contract, data)
                                if (
                                    checks.get("expected_form")
                                    and checks["requires_user_action"]
                                ):
                                    resumed = await client.post(
                                        f"/agent/chat/{result['request_id']}/handoff/resume",
                                        json={"action": "opened"},
                                    )
                                    checks["durable_handoff"] = (
                                        resumed.status_code == 200
                                        and resumed.json().get("workflow") == contract
                                    )
                                result.update(
                                    stop_reason=data.get("stop_reason"),
                                    selected_tools=data.get("selected_tools", []),
                                    checks=checks,
                                )
                        else:
                            result["error"] = f"http_{response.status_code}"
                    except Exception as exc:
                        result["error"] = type(exc).__name__
                    finally:
                        _response_timing.reset(clock)
                    result["status"] = (
                        "error"
                        if "error" in result
                        else "passed"
                        if all(result["checks"].values())
                        else "failed"
                    )
                    result["latency_ms"] = round((perf_counter() - now) * 1000, 2)
                    limits = (
                        [
                            row
                            for row in usage.calls[model_call_start:]
                            if row.get("provider_http_status") == 429
                        ]
                        if concurrency == 1
                        else []
                    )
                    if concurrency == 1:
                        provider_errors = sorted(
                            {
                                call["provider_http_status"]
                                for call in usage.calls[model_call_start:]
                                if type(call.get("provider_http_status")) is int
                                and call["provider_http_status"] >= 400
                            }
                        )
                        if provider_errors:
                            result["provider_http_errors"] = provider_errors
                    if limits:
                        result["provider_limits"] = [
                            {
                                key: row[key]
                                for key in (
                                    "provider_limit",
                                    "provider_retry_after_seconds",
                                )
                                if key in row
                            }
                            for row in limits
                        ]
                        if result["status"] == "failed":
                            result.update(status="error", error="provider_limited_case")
                    if any(
                        row.get("provider_limit") == "quota_exhausted" for row in limits
                    ):
                        report["stopped_reason"] = "provider_quota_exhausted"
                    elif limits and (
                        stop_on_rate_limit
                        or cooldowns >= 6
                        or any(
                            row.get("provider_retry_after_seconds", 0) > 15
                            for row in limits
                        )
                    ):
                        report["stopped_reason"] = "provider_rate_limited"
                    elif limits:
                        cooldowns += 1
                        cooldown_until = perf_counter() + 15
                        report["rate_limit_cooldowns"] = cooldowns
                return result

            with patch.object(routes, "agent", engine):
                tasks = [asyncio.create_task(run_case(case)) for case in cases]
                for task in asyncio.as_completed(tasks):
                    result = await task
                    report["results"].append(result)
                    report["results"].sort(key=lambda row: row["id"])
                    report["summary"] = dict(
                        Counter(row["status"] for row in report["results"])
                    )
                    report["outcomes"] = outcome_counts(report)
                    report["attempted"] = len(report["results"]) - report[
                        "summary"
                    ].get("skipped", 0)
                    report["attempted_this_session"] += result["status"] != "skipped"
                    session_passed += result["status"] == "passed"
                    report["provider_usage"] = usage.report(prices, session_passed)
                    report["latency"] = {
                        "successful_response": latency_distribution(
                            [
                                row["latency_ms"]
                                for row in report["results"]
                                if row["status"] == "passed"
                            ]
                        ),
                        "sse_first_text_event": latency_distribution(
                            [
                                row["ttft_ms"]
                                for row in report["results"]
                                if "ttft_ms" in row
                            ]
                        ),
                    }
                    print(
                        f"{len(report['results'])}/{report['planned']} {result['id']} {result['status']}",
                        flush=True,
                    )
                    write_report(report, start)


def write_report(report, path):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument(
        "--profile", help="Use one existing trusted model profile for this evaluation."
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume the same saved scenario and model release.",
    )
    parser.add_argument(
        "--model-prices", nargs=2, type=float, metavar=("INPUT", "OUTPUT")
    )
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 3, 4), default=2)
    parser.add_argument("--stop-on-rate-limit", action="store_true")
    parser.add_argument(
        "--model-rpm", type=int, help="Limit actual model request starts per minute."
    )
    parser.add_argument(
        "--max-cases",
        type=int,
        help="Run up to this many pending cases in this session.",
    )
    parser.add_argument(
        "--case", type=int, action="append", help="Retest a case by row number."
    )
    args = parser.parse_args()
    if any(
        value is not None and value < 1 for value in (args.model_rpm, args.max_cases)
    ):
        parser.error("--model-rpm and --max-cases must be positive.")
    if args.resume and args.concurrency != 1:
        parser.error("--resume requires --concurrency 1.")
    if args.stop_on_rate_limit and args.concurrency != 1:
        parser.error("--stop-on-rate-limit requires --concurrency 1.")
    if args.model_prices and not all(
        isfinite(price) and price >= 0 for price in args.model_prices
    ):
        parser.error(
            "--model-prices must be non-negative USD values per million tokens."
        )
    with args.dataset.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    contracts = WORKFLOWS | {
        "direct",
        "clarify",
        "pets",
        "feeding",
        "weight",
        "visit",
        "missing",
        "clinic_weight",
        "clinic_visit",
        "cross",
    }
    if not rows or any(
        not (row.get("message") or "").strip()
        or not (row.get("group") or "").strip()
        or row.get("contract") not in contracts
        for row in rows
    ):
        parser.error(
            "Dataset requires a non-empty message, group and supported contract per row."
        )
    if len({row["message"].strip() for row in rows}) != len(rows):
        parser.error("Dataset contains duplicate prompts.")
    cases = [
        (i, row["group"], row["contract"], row["message"])
        for i, row in enumerate(rows, 1)
        if not args.case or i in args.case
    ]
    if args.case and len(cases) != len(set(args.case)):
        parser.error(f"--case must select rows 1 through {len(rows)}.")
    report = {
        "dataset": args.dataset.name,
        "dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        "runtime_sha256": runtime_fingerprint(),
        "case_ids": [case[0] for case in cases],
        "planned": len(cases),
        "attempted": 0,
        "concurrency": args.concurrency,
        "results": [],
    }
    if args.resume:
        try:
            previous = json.loads(args.report.read_text(encoding="utf-8"))
            report, pending = prepare_resume(previous, report)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(f"Cannot resume: {exc}")
        if not pending:
            print("All saved cases have a terminal quality result.")
            return int(report["summary"].get("passed", 0) != report["planned"])
        cases = [case for case in cases if case[0] in pending]
    if args.max_cases is not None:
        cases = cases[: args.max_cases]
    args.report.parent.mkdir(parents=True, exist_ok=True)
    try:
        with select_benchmark_model(args.profile):
            asyncio.run(
                evaluate(
                    cases,
                    args.concurrency,
                    report,
                    args.report,
                    args.model_prices,
                    args.stop_on_rate_limit or args.resume,
                    args.model_rpm,
                )
            )
    except ValueError as exc:
        parser.error(str(exc))
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        report["baseline_comparison"] = compare_cases(baseline, report)
        write_report(report, args.report)
    return int(report["summary"].get("passed", 0) != report["planned"])


if __name__ == "__main__":
    sys.exit(main())
