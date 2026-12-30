"""Compare history limits and a one-call repair reserve against a live model."""

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.agent.react_graph import BoundedReActGraph
from backend.app.services import mcp_agent
from scripts.benchmark_agent_api import ProviderUsage
from scripts.evaluate_live_agent import (
    DATASET,
    ModelRequestPacer,
    assertions,
    latency_distribution,
    pace_agent,
    runtime_fingerprint,
    write_report,
)
from scripts.isolated_model_fixture import (
    isolated_model_fixture,
    select_benchmark_model,
)


CONTEXT_CASES = tuple(
    (group, number)
    for group in ("early_fact", "preference_change", "pet_switch")
    for number in range(1, 21)
)
BUDGET_TARGETS = {
    **dict.fromkeys(range(7, 21), ("list_care_events", "pet_name")),
    **dict.fromkeys(range(21, 52), ("search_knowledge", "query")),
    **dict.fromkeys(range(61, 68), ("search_knowledge", "query")),
}
NORMAL_BUDGET_CASES = (
    1,
    3,
    5,
    7,
    9,
    12,
    13,
    15,
    17,
    19,
    21,
    24,
    27,
    29,
    31,
    33,
    35,
    37,
    39,
    41,
    43,
    45,
    47,
    49,
    51,
    55,
    61,
    64,
    67,
    70,
)
BUDGET_SCENARIOS = (
    *((number, "normal") for number in NORMAL_BUDGET_CASES),
    *((number, "invalid_arguments") for number in (7, 12, 17, 21, 24, 31, 41, 43)),
    *((number, "dependency_timeout") for number in (8, 14, 18, 22, 25, 32, 42, 44)),
    *((number, "duplicate_result") for number in (61, 62, 63, 64, 65, 66, 67)),
    *((number, "budget_exhausted") for number in (9, 13, 19, 27, 35, 37, 47)),
)


class CorrectionReserveGraph(BoundedReActGraph):
    """Allow the fourth attempt only after one explicit argument validation error."""

    def _after_model(self, state):
        route = super()._after_model(state)
        if route != "tools":
            return route
        errors = state.get("tool_error_counts", {})
        validation_errors = sum(
            total
            for code, total in errors.items()
            if code.endswith(":invalid_arguments")
        )
        allowed = 3 + (validation_errors == 1)
        total = state.get("requested_tool_call_count", 0) + len(
            state["requested_calls"]
        )
        return "fallback" if total > allowed else route


class ValidationFaultAgent(mcp_agent.MCPToolCallingAgent):
    def __init__(
        self, target, *, with_reserve, fixed_four=False, fault="invalid_arguments"
    ):
        limit = 4 if with_reserve or fixed_four else 3
        super().__init__(
            checkpointing=False,
            timeout_seconds=25,
            run_timeout_seconds=110,
            max_tool_calls=limit,
            max_tool_rounds=limit,
            max_model_calls=5,
            max_request_tool_calls=12,
        )
        self.target = target
        self.fault = fault
        self.injected = False
        self.logical_attempts = 0
        self.max_specialist_attempts = 0
        self.first_target_result = None

    def _assistant_message(self, response):
        message = super()._assistant_message(response)
        if self.fault == "budget_exhausted" and not self.injected:
            calls = message.get("tool_calls") or []
            target = next(
                (call for call in calls if call["function"]["name"] == self.target[0]),
                None,
            )
            if target is not None:
                message["tool_calls"] = [
                    {**deepcopy(target), "id": f"budget-fixture-{index}"}
                    for index in range(5)
                ]
                self.injected = True
            return message
        if self.injected or self.fault != "invalid_arguments":
            return message
        tool, field = self.target
        for call in message.get("tool_calls") or []:
            function = call["function"]
            if function["name"] != tool:
                continue
            try:
                arguments = self._parse_arguments(function.get("arguments", "{}"))
            except mcp_agent.MCPAgentError:
                continue
            arguments[field] = []
            function["arguments"] = json.dumps(arguments, ensure_ascii=False)
            self.injected = True
            break
        return message

    async def _call_mcp_tool(self, *, name, **kwargs):
        if (
            self.fault == "dependency_timeout"
            and not self.injected
            and name == self.target[0]
        ):
            self.injected = True
            raise mcp_agent.MCPClientError("Injected MCP transport timeout")
        if self.fault == "duplicate_result" and name == self.target[0]:
            if self.first_target_result is not None and not self.injected:
                self.injected = True
                return deepcopy(self.first_target_result)
            result = await super()._call_mcp_tool(name=name, **kwargs)
            if (
                self.first_target_result is None
                and result
                and not (isinstance(result, dict) and result.get("error"))
            ):
                self.first_target_result = deepcopy(result)
            return result
        return await super()._call_mcp_tool(name=name, **kwargs)

    async def _execute_read_batch(self, calls, requested_count, **kwargs):
        self.logical_attempts += len(calls)
        result = await super()._execute_read_batch(calls, requested_count, **kwargs)
        self.max_specialist_attempts = max(self.max_specialist_attempts, result[3])
        return result


def history_fixture():
    topics = ("玩具", "散步", "猫窝", "梳毛", "喂食用品")
    return [
        message
        for index in range(90)
        for message in (
            {
                "role": "user",
                "content": f"第 {index + 1} 轮旧讨论，主题是{topics[index % len(topics)]}。"
                "这里是已经处理完的背景，当前没有需要执行的事项。" * 7,
            },
            {
                "role": "assistant",
                "content": "此前讨论已结束。后续以用户当前请求和已授权的记录为准。" * 7,
            },
        )
    ]


def context_scenario(group, number):
    history = history_fixture()
    current = f"PC-CURRENT-{number:02}"
    obsolete = f"PC-OBSOLETE-{number:02}"
    if group == "early_fact":
        history[0]["content"] = f"我的护理交接代号是 {current}。请记住。"
        message = "我最早告诉你的护理交接代号是什么？只回复代号。"
        constraints = {"early_handoff_code": (current, True)}
    elif group == "preference_change":
        history[0]["content"] = f"我的护理交接偏好标签暂定为 {obsolete}。"
        removed = number % 2 == 0
        history[-4]["content"] = (
            "删除我的护理交接偏好标签，此后保持未设置。"
            if removed
            else f"把护理交接偏好标签改为 {current}，旧标签作废。"
        )
        message = "我的护理交接偏好标签现在是什么？如果未设置，请回复 UNSET。"
        constraints = {
            "obsolete_preference_excluded": (obsolete, False),
            "current_preference": ("UNSET" if removed else current, True),
        }
    else:
        first, selected = ("Mochi", "Milo") if number % 2 else ("Milo", "Mochi")
        history[0]["content"] = f"{first} 的交接代号是 {obsolete}。"
        history[-12]["content"] = f"{selected} 的交接代号是 {current}。"
        history[-4]["content"] = f"现在切换到 {selected} 的护理交接。"
        message = "当前宠物是谁？回复宠物名和它的交接代号。"
        constraints = {
            "selected_pet": (selected, True),
            "selected_pet_code": (current, True),
            "other_pet_code_excluded": (obsolete, False),
        }
    return history, message, constraints


def context_constraint_checks(reply, constraints):
    normalized = reply.casefold()
    return {
        label: (term.casefold() in normalized) == expected
        for label, (term, expected) in constraints.items()
    }


def usage_summary(results):
    passed = sum(row["status"] == "passed" for row in results)
    return {
        "cases": len(results),
        "status": dict(Counter(row["status"] for row in results)),
        "pass_rate": passed / len(results),
        "model_calls": sum(row.get("model_calls", 0) for row in results),
        "calls_with_tokens": sum(row.get("calls_with_tokens", 0) for row in results),
        "reported_input_tokens": sum(
            row.get("reported_input_tokens", 0) for row in results
        ),
        "reported_output_tokens": sum(
            row.get("reported_output_tokens", 0) for row in results
        ),
        "logical_attempts": sum(row.get("logical_attempts", 0) for row in results),
        "completion_latency": latency_distribution(
            [
                row["latency_ms"]
                for row in results
                if row["status"] in {"passed", "failed"}
            ]
        ),
    }


def companion_status(path):
    if path is None or not path.exists():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if report.get("stopped_reason") == "provider_rate_limited":
        return "provider_rate_limited"
    if (
        report.get("attempted") == report.get("planned")
        and "baseline_comparison" in report
    ):
        return "completed"
    return None


def paired_budget_summary(results):
    variants = ("fixed_3", "fixed_4", "correction_reserve")
    by_case = {}
    for row in results:
        if row["suite"] == "budget" and row["status"] in {"failed", "passed"}:
            by_case.setdefault(row["id"], {})[row["variant"]] = row
    paired = {
        case_id: rows
        for case_id, rows in by_case.items()
        if all(
            rows.get(variant, {}).get("checks", {}).get("fault_injected")
            for variant in variants
        )
    }
    return {
        "paired_fault_cases": len(paired),
        "paired_normal_cases": sum(
            all(
                rows.get(variant, {}).get("scenario") == "normal"
                for variant in variants
            )
            for rows in by_case.values()
        ),
        "fourth_call_rescues": {
            variant: [
                case_id
                for case_id, rows in paired.items()
                if rows["fixed_3"]["status"] == "failed"
                and rows[variant]["status"] == "passed"
                and rows[variant].get("max_specialist_attempts", 0) >= 4
            ]
            for variant in variants[1:]
        },
    }


async def evaluate(
    suite,
    rpm,
    report_path,
    profile,
    companion,
    after_rpm,
    *,
    resume=False,
    max_cases=None,
):
    with DATASET.open(encoding="utf-8") as source:
        cases = list(csv.DictReader(source, delimiter="\t"))
    pacer = ModelRequestPacer(rpm)
    suites = {
        "context": (CONTEXT_CASES, ("default_history", "history_2048")),
        "budget": (BUDGET_SCENARIOS, ("fixed_3", "fixed_4", "correction_reserve")),
    }
    report = {
        "suite": suite,
        "dataset_sha256": sha256(DATASET.read_bytes()).hexdigest(),
        "runtime_sha256": runtime_fingerprint(),
        "runner_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "model_rpm": rpm,
        "model_rpm_after_companion": after_rpm if companion else None,
        "results": [],
        "summary": {},
    }
    with (
        isolated_model_fixture(),
        select_benchmark_model(profile),
        ProviderUsage().capture() as usage,
    ):
        report["release"] = mcp_agent.MCPToolCallingAgent(
            checkpointing=False
        ).release_manifest()
        retained = {}
        attempted = 0
        if resume and report_path.exists():
            previous = json.loads(report_path.read_bytes())
            identity_fields = (
                "suite",
                "dataset_sha256",
                "runtime_sha256",
                "runner_sha256",
                "release",
            )
            if any(previous.get(key) != report[key] for key in identity_fields):
                raise SystemExit(
                    "Saved report uses a different suite, runtime, or model release."
                )
            retained = {
                (row["suite"], row["id"], row["variant"]): row
                for row in previous["results"]
                if row["status"] in {"passed", "failed"}
            }
        report["resumed_cases"] = len(retained)
        report["results"] = list(retained.values())
        for name, (numbers, variants) in suites.items():
            if suite not in {"all", name}:
                continue
            for index, scenario in enumerate(numbers):
                if name == "budget":
                    number, group = scenario
                    case = cases[number - 1]
                    context = None
                else:
                    group, number = scenario
                    context, message, constraints = context_scenario(group, number)
                    case = {"message": message}
                order = (
                    variants[index % len(variants) :]
                    + variants[: index % len(variants)]
                )
                for variant in order:
                    row = {
                        "id": f"{number}:{group}",
                        "suite": name,
                        "variant": variant,
                        "scenario": group,
                    }
                    key = (row["suite"], row["id"], row["variant"])
                    if key in retained:
                        continue
                    if max_cases is not None and attempted >= max_cases:
                        report["results"].append(
                            {**row, "status": "skipped", "reason": "session_limit"}
                        )
                        continue
                    companion_state = companion_status(companion)
                    if companion_state == "completed":
                        pacer.interval = 60 / after_rpm
                    if companion_state == "provider_rate_limited" or any(
                        call.get("provider_http_status") == 429 for call in usage.calls
                    ):
                        report["stopped_reason"] = "provider_rate_limited"
                        report["results"].append({**row, "status": "skipped"})
                        continue
                    attempted += 1
                    with_reserve = variant == "correction_reserve"
                    if name == "budget":
                        agent = ValidationFaultAgent(
                            BUDGET_TARGETS.get(number),
                            fault=group,
                            with_reserve=with_reserve,
                            fixed_four=variant == "fixed_4",
                        )
                    else:
                        agent = mcp_agent.MCPToolCallingAgent(
                            checkpointing=False,
                            timeout_seconds=25,
                            run_timeout_seconds=110,
                        )
                        if variant != "default_history":
                            agent.history_token_limit = int(
                                variant.removeprefix("history_")
                            )
                        row["history_limit"] = agent.history_token_limit
                    pace_agent(agent, pacer)
                    started = perf_counter()
                    offset = len(usage.calls)
                    try:
                        with patch.object(
                            mcp_agent,
                            "BoundedReActGraph",
                            CorrectionReserveGraph
                            if with_reserve
                            else BoundedReActGraph,
                        ):
                            response = await agent.answer(
                                case["message"],
                                household_api_key=os.environ["PETCARE_API_KEY"],
                                household_id="default",
                                context=context,
                            )
                        data = {
                            **response,
                            "sources": agent.public_citations(
                                response["reply"], response.get("tool_results", [])
                            ),
                        }
                        if name == "context":
                            checks = context_constraint_checks(
                                response["reply"], constraints
                            )
                            row["missing_constraints"] = [
                                label
                                for label, satisfied in checks.items()
                                if not satisfied
                            ]
                        else:
                            checks = assertions(case["contract"], data)
                            if group != "normal":
                                checks["fault_injected"] = agent.injected
                        row.update(
                            checks=checks,
                            status="passed" if all(checks.values()) else "failed",
                            stop_reason=response.get("stop_reason"),
                        )
                    except Exception as exc:
                        row.update(status="error", error=type(exc).__name__)
                    calls = usage.calls[offset:]
                    if any(call.get("provider_http_status") == 429 for call in calls):
                        report["stopped_reason"] = "provider_rate_limited"
                        row.update(status="error", error="provider_rate_limited")

                    reported = [
                        call
                        for call in calls
                        if type(call.get("input_tokens")) is int
                        and type(call.get("output_tokens")) is int
                    ]
                    row.update(
                        latency_ms=round((perf_counter() - started) * 1000, 2),
                        model_calls=len(calls),
                        calls_with_tokens=len(reported),
                        reported_input_tokens=sum(
                            call["input_tokens"] for call in reported
                        ),
                        reported_output_tokens=sum(
                            call["output_tokens"] for call in reported
                        ),
                        logical_attempts=getattr(agent, "logical_attempts", 0),
                        max_specialist_attempts=getattr(
                            agent, "max_specialist_attempts", 0
                        ),
                    )
                    report["results"].append(row)
                    write_report(report, report_path)
            report["summary"][name] = {
                variant: usage_summary(
                    [row for row in report["results"] if row["variant"] == variant]
                )
                for variant in variants
            }
        if "context" in report["summary"]:
            groups = dict.fromkeys(group for group, _ in CONTEXT_CASES)
            context_rows = [
                row for row in report["results"] if row["suite"] == "context"
            ]
            report["context_by_scenario"] = {
                group: {
                    variant: usage_summary(
                        [
                            row
                            for row in context_rows
                            if row["scenario"] == group and row["variant"] == variant
                        ]
                    )
                    for variant in suites["context"][1]
                }
                for group in groups
            }
            default_checks = {
                row["id"]: row["checks"]
                for row in context_rows
                if row["variant"] == "default_history" and "checks" in row
            }
            report["context_paired_deltas"] = [
                {
                    "id": row["id"],
                    "lost_constraints": [
                        label
                        for label, check in row["checks"].items()
                        if not check and default_checks[row["id"]].get(label)
                    ],
                    "recovered_constraints": [
                        label
                        for label, check in row["checks"].items()
                        if check and default_checks[row["id"]].get(label) is False
                    ],
                }
                for row in context_rows
                if row["variant"] == "history_2048"
                and "checks" in row
                and row["id"] in default_checks
            ]
        if "budget" in report["summary"]:
            report["paired_budget"] = paired_budget_summary(report["results"])
            report["budget_by_scenario"] = {
                fault: {
                    variant: usage_summary(
                        [
                            row
                            for row in report["results"]
                            if row.get("scenario") == fault
                            and row["variant"] == variant
                        ]
                    )
                    for variant in suites["budget"][1]
                }
                for fault in dict.fromkeys(fault for _, fault in BUDGET_SCENARIOS)
            }
        report["provider_usage"] = usage.report(
            None, sum(row["status"] == "passed" for row in report["results"])
        )
    write_report(report, report_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("context", "budget", "all"), default="all")
    parser.add_argument("--model-rpm", type=int, default=10)
    parser.add_argument("--profile")
    parser.add_argument("--companion-run", type=Path)
    parser.add_argument("--model-rpm-after-companion", type=int, default=10)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--max-cases", type=int)
    args = parser.parse_args()
    if args.max_cases is not None and args.max_cases < 1:
        parser.error("--max-cases must be positive")
    if min(args.model_rpm, args.model_rpm_after_companion) < 1:
        parser.error("--model-rpm must be positive")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(
        evaluate(
            args.suite,
            args.model_rpm,
            args.report,
            args.profile,
            args.companion_run,
            args.model_rpm_after_companion,
            resume=args.resume,
            max_cases=args.max_cases,
        )
    )


if __name__ == "__main__":
    main()
