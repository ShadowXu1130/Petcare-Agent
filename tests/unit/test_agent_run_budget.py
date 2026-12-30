import asyncio
import unittest
from decimal import Decimal

from backend.app.agent.run_budget import (
    ModelCallBudgetExceeded,
    bound_request,
    bound_stream,
    reserve_model_call,
    reserve_mcp_attempt,
    reserve_tool_batch,
    specialist_budget,
    specialist_budget_pair,
)
from backend.app.services.model_adapter import MCPAgentError


class BudgetedAgent:
    max_request_model_calls = 1
    max_request_tool_calls = 2
    max_request_model_tokens = 10
    max_request_mcp_attempts = 2
    max_estimated_model_cost = Decimal("0.001")
    run_timeout_seconds = 0.1

    @bound_request
    async def nested(self):
        reserve_model_call()

    @bound_request
    async def reserve(self, kind):
        if kind == "tokens":
            reserve_model_call(11)
        elif kind == "cost":
            reserve_model_call(1, Decimal("0.002"))
        else:
            for _ in range(3):
                reserve_mcp_attempt()

    @bound_stream
    async def stream(self, mode):
        await self.nested()
        yield "first"
        if mode == "model":
            reserve_model_call()
        elif mode == "tools":
            reserve_tool_batch(1)
            reserve_tool_batch(2)
        else:
            await asyncio.Event().wait()


class AgentRunBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_sequential_dependency_reserves_knowledge_budget_after_failed_extra_attempt(
        self,
    ):
        check = self.assertEqual
        expect = self.assertRaises

        class SequentialAgent(BudgetedAgent):
            max_request_model_calls = 5
            max_request_tool_calls = 6
            max_request_model_tokens = 100
            max_request_mcp_attempts = 6

            @bound_request
            async def execute(self):
                parent, dependent = specialist_budget_pair("sequential")
                check(
                    (parent.remaining_tool_calls, dependent.remaining_tool_calls),
                    (4, 2),
                )
                with specialist_budget(parent):
                    for _ in range(4):
                        reserve_mcp_attempt()
                    with expect(MCPAgentError):
                        reserve_mcp_attempt()
                with specialist_budget(dependent):
                    reserve_mcp_attempt()
                    reserve_mcp_attempt()
                    reserve_model_call(10)
                with expect(MCPAgentError):
                    reserve_mcp_attempt()

        await SequentialAgent().execute()

    async def test_specialists_cannot_consume_each_others_or_coordinator_budget(self):
        assert_raises = self.assertRaises

        class TwoSpecialists(BudgetedAgent):
            max_request_model_calls = 5
            max_request_model_tokens = 100

            @bound_request
            async def execute(self):
                household, knowledge = specialist_budget_pair()

                async def branch(quota):
                    with specialist_budget(quota):
                        reserve_tool_batch(1)
                        reserve_mcp_attempt()
                        reserve_model_call(10)
                        reserve_model_call(10)
                        with assert_raises(ModelCallBudgetExceeded):
                            reserve_model_call(10)
                        with assert_raises(MCPAgentError):
                            reserve_tool_batch(1)

                await asyncio.gather(branch(household), branch(knowledge))
                reserve_model_call(10)
                with assert_raises(ModelCallBudgetExceeded):
                    reserve_model_call(10)

        await TwoSpecialists().execute()

    async def test_token_and_mcp_attempt_budgets_are_enforced_before_dispatch(self):
        with self.assertRaisesRegex(ModelCallBudgetExceeded, "token budget"):
            await BudgetedAgent().reserve("tokens")
        with self.assertRaisesRegex(ModelCallBudgetExceeded, "cost budget"):
            await BudgetedAgent().reserve("cost")
        with self.assertRaisesRegex(MCPAgentError, "MCP attempt"):
            await BudgetedAgent().reserve("mcp")

    async def test_nested_call_and_stream_share_one_model_budget(self):
        stream = BudgetedAgent().stream("model")
        self.assertEqual(await anext(stream), "first")
        with self.assertRaises(ModelCallBudgetExceeded):
            await anext(stream)

    async def test_over_budget_tool_batch_is_rejected(self):
        stream = BudgetedAgent().stream("tools")
        self.assertEqual(await anext(stream), "first")
        with self.assertRaisesRegex(MCPAgentError, "tool-call budget"):
            await anext(stream)

    async def test_deadline_applies_after_the_first_stream_event(self):
        stream = BudgetedAgent().stream("deadline")
        self.assertEqual(await anext(stream), "first")
        with self.assertRaisesRegex(MCPAgentError, "total deadline"):
            await anext(stream)
