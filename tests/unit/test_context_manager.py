import json
import unittest

from backend.app.agent.context_manager import ContextManager
from backend.app.agent.tool_observation import observation_content
from scripts.evaluate_context_compaction import evaluate


def tool_pair(name, output):
    return [
        {
            "role": "assistant",
            "content": None,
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


class ContextManagerTests(unittest.TestCase):
    def test_offline_baseline_comparison(self):
        reports = evaluate()
        self.assertTrue(all(report["passed"] for report in reports), reports)

    def test_task_excerpt_survives_second_budget_pass(self):
        goal = "查 DouDou 最近7天的记录。不要保存。"
        system = {"role": "system", "content": "safety"}
        user = {"role": "user", "content": "继续处理。"}
        manager = ContextManager(max_input_tokens=208, response_reserve_tokens=32)
        initial = manager.build(
            system=system,
            history=[{"role": "user", "content": goal + "详细背景" * 350}],
            current_user=user,
        )
        final = manager.rebuild(
            [
                *initial.messages,
                *tool_pair("records", {"total_events": 20, "events": ["large " * 600]}),
            ]
        )
        self.assertIn("查 DouDou 最近7天的记录。", str(final.messages))
        self.assertIn("不要保存。", str(final.messages))

    def test_compaction_keeps_an_exact_earlier_user_constraint(self):
        constraint = "周一只查半包罐头的喂食记录，不要发邮件。"
        result = ContextManager(max_input_tokens=190, response_reserve_tokens=32).build(
            system={"role": "system", "content": "safety"},
            history=[
                {"role": "user", "content": constraint},
                {"role": "assistant", "content": "details " * 400},
                {"role": "user", "content": "unrelated " * 26},
            ],
            current_user={"role": "user", "content": "继续处理。"},
        )
        self.assertTrue(result.compressed)
        self.assertTrue(
            any(constraint in message["content"] for message in result.messages)
        )

    def test_tight_budget_keeps_constraint_from_a_previous_summary(self):
        manager = ContextManager()
        constraint = "未经确认不要发送邮件。"
        previous = manager._history_summary(
            [
                {
                    "role": "user",
                    "content": "需要整理喂食记录" * 18
                    + "。"
                    + constraint
                    + "背景" * 150,
                }
            ],
            500,
            allow_partial=False,
        )
        shortest = manager._history_summary(
            [{"role": "user", "content": constraint}], 500, allow_partial=False
        )
        result = manager._history_summary(
            [previous], manager._cost([shortest]), allow_partial=True
        )
        self.assertEqual(result, shortest)

    def test_summary_preserves_failed_and_successful_tool_outcomes(self):
        reference = "a" * 32
        history = [
            *tool_pair("A", {"error": "timeout", "retryable": True}),
            *tool_pair("B", {"error": "rate_limit"}),
            *tool_pair("C", {"error": "provider_error"}),
            *tool_pair("E", {"artifact_id": reference, "results": ["details " * 1000]}),
        ]
        result = ContextManager(max_input_tokens=270, response_reserve_tokens=32).build(
            system={"role": "system", "content": "safety"},
            history=history,
            current_user={"role": "user", "content": "继续上一个任务"},
        )
        summary = next(
            message["content"]
            for message in result.messages
            if (message.get("content") or "").startswith("Past context. ")
        )
        self.assertIn(reference, summary)
        self.assertNotIn("details", summary)
        for name, outcome in zip(
            ("A", "B", "C", "E"),
            ("timeout", "rate_limit", "provider_error", "ok"),
            strict=True,
        ):
            self.assertIn(name, summary)
            self.assertIn(outcome, summary)
        self.assertLessEqual(result.estimated_tokens, 238)

    def test_active_summary_preserves_an_older_execution_and_newest_pair(self):
        older = tool_pair("A", {"error": "timeout", "retryable": True})
        older[0]["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {"search": "long input " * 100}
        )
        newest = tool_pair("E", {"results": ["nearby clinic"]})
        user = {"role": "user", "content": "Find a vet clinic."}
        result = ContextManager(
            max_input_tokens=270, response_reserve_tokens=32
        ).rebuild([{"role": "system", "content": "safety"}, user, *older, *newest])
        self.assertIn("call-A", result.messages[1]["content"])
        self.assertIn("timeout", result.messages[1]["content"])
        self.assertEqual(result.messages[-3:], [user, *newest])
        self.assertLessEqual(result.estimated_tokens, 238)
        second = ContextManager(
            max_input_tokens=270, response_reserve_tokens=32, history_token_limit=0
        ).rebuild(result.messages)
        self.assertIn("call-A", second.messages[1]["content"])
        self.assertIn("timeout", second.messages[1]["content"])
        self.assertEqual(second.messages[-3:], [user, *newest])

    def test_large_active_result_is_compacted_without_mutating_graph_evidence(self):
        reference = "b" * 32
        user = {"role": "user", "content": "周一没有喂药，只喂了半包。"}
        pair = tool_pair(
            "list_care_events",
            {
                "artifact_id": reference,
                "total_events": 1,
                "feeding_quantity_totals": {"包": 0.5},
                "events": [{"notes": "喂食记录" * 900}],
            },
        )
        result = ContextManager(
            max_input_tokens=270, response_reserve_tokens=40
        ).rebuild([{"role": "system", "content": "safety"}, user, *pair])

        self.assertTrue(result.compressed)
        self.assertIs(result.messages[1], user)
        self.assertEqual(result.messages[-1]["tool_call_id"], pair[-1]["tool_call_id"])
        compact = json.loads(result.messages[-1]["content"])
        self.assertEqual(compact["data"]["artifact_id"], reference)
        self.assertEqual(compact["data"]["feeding_quantity_totals"], {"包": 0.5})
        self.assertTrue(compact["context_truncated"])
        self.assertIn("喂食记录", pair[-1]["content"])
        self.assertLessEqual(result.estimated_tokens, 230)

    def test_compacts_old_history_and_preserves_current_request(self) -> None:
        manager = ContextManager(
            max_input_tokens=260,
            response_reserve_tokens=40,
            counter=len,
        )
        history = [
            {"role": "user", "content": "old question " * 5},
            {"role": "assistant", "content": "old answer " * 5},
            {"role": "user", "content": "recent pet is DouDou"},
            {"role": "assistant", "content": "noted"},
        ]

        result = manager.build(
            system={"role": "system", "content": "safety"},
            history=history,
            current_user={"role": "user", "content": "what did it eat?"},
        )

        self.assertTrue(result.compressed)
        self.assertEqual(result.messages[0]["role"], "system")
        self.assertEqual(result.messages[-1]["content"], "what did it eat?")
        self.assertLessEqual(result.estimated_tokens, 220)

    def test_tool_call_and_tool_result_are_kept_or_evicted_together(self) -> None:
        manager = ContextManager(
            max_input_tokens=500,
            response_reserve_tokens=50,
            counter=len,
        )
        tool_pair = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "one"}],
            },
            {"role": "tool", "tool_call_id": "one", "content": "result"},
        ]
        result = manager.build(
            system={"role": "system", "content": "safety"},
            history=tool_pair,
            current_user={"role": "user", "content": "continue"},
        )
        roles = [message["role"] for message in result.messages]
        self.assertEqual(roles.count("assistant"), roles.count("tool"))

    def test_rebuild_preserves_active_tool_trajectory_after_current_user(self) -> None:
        manager = ContextManager(
            max_input_tokens=500,
            response_reserve_tokens=50,
            counter=len,
        )
        messages = [
            {"role": "system", "content": "safety"},
            {"role": "user", "content": "old " * 30},
            {"role": "assistant", "content": "answer " * 30},
            {"role": "user", "content": "current request"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call-1"}],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": "result"},
        ]

        result = manager.rebuild(messages)

        current_index = next(
            index
            for index, message in enumerate(result.messages)
            if message.get("content") == "current request"
        )
        self.assertEqual(
            [message["role"] for message in result.messages[current_index:]],
            ["user", "assistant", "tool"],
        )


if __name__ == "__main__":
    unittest.main()
