from unittest import IsolatedAsyncioTestCase, TestCase

from scripts.evaluate_live_controls import (
    CorrectionReserveGraph,
    ValidationFaultAgent,
    paired_budget_summary,
)


class LiveControlTests(TestCase):
    def test_only_one_validation_error_opens_the_fourth_tool_slot(self):
        graph = CorrectionReserveGraph(
            call_model=None,
            execute_tools=None,
            finalize=None,
            initial_tool_choice="required",
            max_tool_calls=4,
        )
        state = {
            "requested_calls": [{}],
            "requested_tool_call_count": 3,
        }
        self.assertEqual(graph._after_model(state), "fallback")
        for code, count, expected in (
            ("search_knowledge:invalid_arguments", 1, "tools"),
            ("search_knowledge:invalid_arguments", 2, "fallback"),
            ("search_knowledge:provider_timeout", 1, "fallback"),
        ):
            with self.subTest(code=code, count=count):
                self.assertEqual(
                    graph._after_model({**state, "tool_error_counts": {code: count}}),
                    expected,
                )
        self.assertEqual(
            graph._after_model({**state, "requested_calls": []}), "finalize"
        )

    def test_fault_changes_only_first_target_arguments_and_preserves_call_metadata(
        self,
    ):
        agent = ValidationFaultAgent(("search_knowledge", "query"), with_reserve=False)
        tool_call = {
            "id": "tool-1",
            "function": {"name": "search_knowledge", "arguments": '{"query":"demo"}'},
            "provider_metadata": "keep",
        }
        first = {"choices": [{"message": {"tool_calls": [tool_call]}}]}
        changed = agent._assistant_message(first)["tool_calls"][0]
        self.assertEqual(changed["function"]["arguments"], '{"query": []}')
        self.assertEqual(changed["provider_metadata"], "keep")
        original = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                **tool_call,
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": '{"query":"demo"}',
                                },
                            }
                        ]
                    }
                }
            ]
        }
        self.assertEqual(
            agent._assistant_message(original)["tool_calls"][0]["function"][
                "arguments"
            ],
            '{"query":"demo"}',
        )

    def test_budget_comparison_requires_all_three_faults_to_have_been_injected(self):
        def row(case_id, variant, status, attempts):
            return {
                "id": case_id,
                "suite": "budget",
                "variant": variant,
                "status": status,
                "logical_attempts": attempts,
                "max_specialist_attempts": attempts,
                "checks": {"fault_injected": True},
            }

        results = [
            row(1, "fixed_3", "failed", 3),
            row(1, "fixed_4", "passed", 4),
            row(1, "correction_reserve", "passed", 3),
            row(2, "fixed_3", "failed", 3),
            row(2, "fixed_4", "passed", 4),
            row(2, "correction_reserve", "skipped", 0),
        ]
        summary = paired_budget_summary(results)
        self.assertEqual(summary["paired_fault_cases"], 1)
        self.assertEqual(summary["fourth_call_rescues"]["fixed_4"], [1])
        self.assertEqual(summary["fourth_call_rescues"]["correction_reserve"], [])


class BudgetScenarioTests(TestCase):
    def test_matrix_has_thirty_normal_and_thirty_fault_scenarios(self):
        from collections import Counter

        from scripts.evaluate_live_controls import BUDGET_SCENARIOS, BUDGET_TARGETS

        self.assertEqual(len(set(BUDGET_SCENARIOS)), 60)
        self.assertEqual(
            Counter(fault for _, fault in BUDGET_SCENARIOS),
            {
                "normal": 30,
                "invalid_arguments": 8,
                "dependency_timeout": 8,
                "duplicate_result": 7,
                "budget_exhausted": 7,
            },
        )
        self.assertTrue(
            all(
                number in BUDGET_TARGETS
                for number, fault in BUDGET_SCENARIOS
                if fault != "normal"
            )
        )


class BudgetFaultInjectionTests(TestCase):
    def test_oversized_batch_is_rejected_by_all_three_policies(self):
        from backend.app.agent.react_graph import BoundedReActGraph

        agent = ValidationFaultAgent(
            ("search_knowledge", "query"), with_reserve=False, fault="budget_exhausted"
        )
        response = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "original",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": '{"query":"demo"}',
                                },
                            }
                        ]
                    }
                }
            ]
        }
        calls = agent._assistant_message(response)["tool_calls"]
        self.assertTrue(agent.injected)
        self.assertEqual(len({call["id"] for call in calls}), 5)
        for graph_class, limit in (
            (BoundedReActGraph, 3),
            (BoundedReActGraph, 4),
            (CorrectionReserveGraph, 4),
        ):
            graph = graph_class(
                call_model=None,
                execute_tools=None,
                finalize=None,
                initial_tool_choice="required",
                max_tool_calls=limit,
            )
            state = {"requested_calls": calls}
            self.assertEqual(graph._after_model(state), "fallback")
            self.assertEqual(graph._stop_reason(state), "tool_call_budget")


class DuplicateToolResultTests(IsolatedAsyncioTestCase):
    async def test_second_matching_call_replays_first_observation_once(self):
        from unittest.mock import AsyncMock, patch
        from scripts.evaluate_live_controls import mcp_agent

        agent = ValidationFaultAgent(
            ("search_knowledge", "query"), with_reserve=True, fault="duplicate_result"
        )
        with patch.object(
            mcp_agent.MCPToolCallingAgent,
            "_call_mcp_tool",
            new=AsyncMock(side_effect=[{"value": 1}, {"value": 2}]),
        ) as call:
            first = await agent._call_mcp_tool(name="search_knowledge")
            repeated = await agent._call_mcp_tool(name="search_knowledge")
            third = await agent._call_mcp_tool(name="search_knowledge")
        self.assertEqual(first, repeated)
        self.assertIsNot(first, repeated)
        self.assertEqual(third, {"value": 2})
        self.assertEqual(call.await_count, 2)
        self.assertTrue(agent.injected)


def test_context_scenarios_are_balanced_and_score_lost_constraints():
    from collections import Counter

    from scripts.evaluate_live_controls import (
        CONTEXT_CASES,
        context_constraint_checks,
        context_scenario,
    )

    assert Counter(group for group, _ in CONTEXT_CASES) == {
        "early_fact": 20,
        "preference_change": 20,
        "pet_switch": 20,
    }
    for group, number in CONTEXT_CASES:
        history, message, constraints = context_scenario(group, number)
        assert len(history) == 180
        assert message
        reply = " ".join(term for term, required in constraints.values() if required)
        assert all(context_constraint_checks(reply, constraints).values())
        assert not all(context_constraint_checks("", constraints).values())


def test_e2e_outcomes_distinguish_resumed_passes_and_provider_errors():
    from scripts.evaluate_live_agent import outcome_counts

    results = [
        {"id": 1, "status": "passed"},
        {"id": 2, "status": "passed"},
        {"id": 3, "status": "failed", "stop_reason": "partial_result"},
        {"id": 4, "status": "error", "provider_http_errors": [429]},
        {"id": 5, "status": "skipped"},
    ]
    prior = [
        {
            "results_to_retry": [
                {"id": 1, "status": "skipped"},
                {"id": 2, "status": "error"},
            ]
        }
    ]
    assert outcome_counts({"results": results, "prior_sessions": prior}) == {
        "first_pass": 1,
        "pass_after_retry": 1,
        "partial_completion": 1,
        "provider_error": 1,
        "skipped": 1,
        "failed": 0,
        "runtime_error": 0,
    }
