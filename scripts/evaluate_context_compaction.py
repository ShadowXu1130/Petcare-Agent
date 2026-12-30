"""Compare bounded context with an uncompressed baseline using offline fixtures."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from time import perf_counter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.agent.context_manager import ContextManager
from backend.app.agent.tool_observation import (
    observation_content,
    tool_feedback_observation,
)


def tool_pair(name: str, output: dict) -> list[dict]:
    return [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": f"call-{name}", "function": {"name": name, "arguments": "{}"}}
            ],
        },
        {
            "role": "tool",
            "tool_call_id": f"call-{name}",
            "content": observation_content(output),
        },
    ]


def paired(messages: list[dict]) -> bool:
    outstanding: set[str] = set()
    for message in messages:
        calls = message.get("tool_calls") or []
        if message["role"] == "tool":
            call_id = message.get("tool_call_id")
            if call_id not in outstanding:
                return False
            outstanding.remove(call_id)
        elif outstanding:
            return False
        elif calls:
            outstanding = {call["id"] for call in calls}
    return not outstanding


def evaluate() -> list[dict]:
    system = {"role": "system", "content": "Read-only assistant."}
    resume = {"role": "user", "content": "继续刚才的任务。"}
    goal = "给 DouDou 查询最近7天的喂食记录，只出中文预览，不要保存。"
    long_goal = {"role": "user", "content": goal + "详细背景" * 350}
    result = {"total_events": 20, "events": [{"memo": "普通说明" * 1000}]}
    reference = "a" * 32
    cases = [
        (
            "task-and-facts",
            260,
            [system, long_goal, resume, *tool_pair("records", result)],
            [goal],
            20,
        ),
        (
            "tool-failure-and-fallback",
            320,
            [
                system,
                *tool_pair("A", {"error": "timeout"}),
                *tool_pair("B", {"error": "rate_limit"}),
                *tool_pair("C", {"error": "provider_error"}),
                *tool_pair("E", {"artifact_id": reference, **result}),
                resume,
            ],
            [
                "call-A",
                "timeout",
                "call-B",
                "rate_limit",
                "call-C",
                "provider_error",
                "call-E",
                reference,
            ],
            None,
        ),
        (
            "preview-and-time-range",
            260,
            [
                system,
                {
                    "role": "user",
                    "content": "只预览 2026-12-18 至 2026-12-25 的记录。不要写入。"
                    + "补充背景" * 400,
                },
                resume,
            ],
            ["2026-12-18 至 2026-12-25", "不要写入。"],
            None,
        ),
    ]
    for turns in (120, 300):
        history = [
            message
            for index in range(turns)
            for message in (
                {
                    "role": "user",
                    "content": f"合成历史第 {index} 轮。" + "普通说明" * 22,
                },
                {"role": "assistant", "content": "历史背景与当前请求无关。" * 10},
            )
        ]
        cases.append(
            (
                f"history-{turns}-turns",
                320,
                [system, *history, long_goal, resume, *tool_pair("records", result)],
                [goal],
                20,
            )
        )
    reports = []
    for name, budget, original, expected, expected_count in cases:
        baseline = ContextManager(max_input_tokens=100_000, response_reserve_tokens=64)
        bounded = ContextManager(max_input_tokens=budget, response_reserve_tokens=64)
        comparison = {}
        for label, manager in (("baseline", baseline), ("compacted", bounded)):
            start = perf_counter()
            built = manager.rebuild(original)
            prompt = json.dumps(built.messages, ensure_ascii=False)
            counts = [
                (tool_feedback_observation(message["content"]).get("data") or {}).get(
                    "total_events"
                )
                for message in built.messages
                if message["role"] == "tool"
            ]
            comparison[label] = {
                "estimated_tokens": built.estimated_tokens,
                "critical_fields_retained": sum(value in prompt for value in expected),
                "critical_fields_total": len(expected),
                "tool_pairs_valid": paired(built.messages),
                "verified_count_correct": expected_count is None
                or expected_count in counts,
                "context_build_ms": round((perf_counter() - start) * 1000, 3),
            }
        before, after = comparison["baseline"], comparison["compacted"]
        rebuilt = bounded.rebuild(bounded.rebuild(original).messages)
        rebuilt_prompt = json.dumps(rebuilt.messages, ensure_ascii=False)
        recheck = all(value in rebuilt_prompt for value in expected) and paired(
            rebuilt.messages
        )
        reports.append(
            {
                "case": name,
                **comparison,
                "second_pass_critical_fields_and_tool_pairs": recheck,
                "estimated_token_reduction_percent": round(
                    (1 - after["estimated_tokens"] / before["estimated_tokens"]) * 100,
                    1,
                ),
                "passed": after["critical_fields_retained"] == len(expected)
                and after["tool_pairs_valid"]
                and after["verified_count_correct"]
                and recheck
                and after["estimated_tokens"] <= budget - 64,
            }
        )
    return reports


if __name__ == "__main__":
    reports = evaluate()
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    sys.exit(not all(report["passed"] for report in reports))
