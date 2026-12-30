import asyncio
import unittest

from pydantic import ValidationError

from backend.app.agent.supervisor import (
    HybridSupervisorRouter,
    MultiAgentSupervisorGraph,
    RouteDecision,
)


class SupervisorRouterTests(unittest.TestCase):
    def test_parallel_failure_cancels_and_joins_the_other_specialist(self):
        async def run():
            started = asyncio.Event()
            stopped = asyncio.Event()

            async def route(message, context):
                return RouteDecision(
                    route="both", reason="fixture", execution="parallel"
                )

            async def household(message, context):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            async def knowledge(message, context):
                await started.wait()
                raise RuntimeError("knowledge failed")

            async def unexpected(*args):
                raise AssertionError("failed specialists must not be coordinated")

            graph = MultiAgentSupervisorGraph(
                route=route,
                run_knowledge=knowledge,
                run_household=household,
                run_direct=unexpected,
                coordinate=unexpected,
            )
            with self.assertRaisesRegex(RuntimeError, "knowledge failed"):
                await graph.ainvoke({"message": "fixture"})
            self.assertTrue(stopped.is_set())

        asyncio.run(run())

    def test_routes_direct_knowledge_household_both_and_clarify(self) -> None:
        async def semantic_router(message, context):
            raise AssertionError((message, context))

        router = HybridSupervisorRouter(semantic_router)

        self.assertEqual(asyncio.run(router.route("谢谢")).route, "direct")
        self.assertEqual(
            asyncio.run(router.route("你能保存记录之前先让我确认吗？")).route,
            "direct",
        )
        self.assertFalse(router.asks_record_confirmation_policy("请保存这条护理记录。"))
        self.assertEqual(
            asyncio.run(router.route("知识库里猫咪为什么掉毛？")).route,
            "knowledge",
        )
        self.assertEqual(
            asyncio.run(router.route("DouDou 最近有哪些护理记录？")).route,
            "household",
        )
        self.assertEqual(
            asyncio.run(router.route("DouDou 最近的喂食频率合理吗？")).route,
            "both",
        )
        cross = asyncio.run(
            router.route(
                "结合 Mochi 最近的护理记录和知识库里的就诊记录，列出护理事项和体重，区分两个来源。"
            )
        )
        self.assertEqual((cross.route, cross.execution), ("both", "parallel"))
        cross_without_particle = asyncio.run(
            router.route("结合 Mochi 最近的护理记录和知识库就诊记录，报告原样体重。")
        )
        self.assertEqual(
            cross_without_particle.household_query, "列出 Mochi 最近的护理记录。"
        )
        self.assertIn("Mochi", cross_without_particle.knowledge_query)
        self.assertEqual(
            asyncio.run(router.route("它上次打疫苗了吗？")).route, "clarify"
        )
        self.assertEqual(asyncio.run(router.route("What did it eat?")).route, "clarify")
        roster = asyncio.run(router.route("查一下我登记了几只宠物，并列出它们。"))
        self.assertEqual(roster.route, "household")
        self.assertEqual(
            asyncio.run(
                router.route(
                    "According to the knowledge base, which vaccine brand did Mochi receive? "
                    "If it is not documented, say so without guessing."
                )
            ).route,
            "knowledge",
        )

    def test_ambiguous_route_uses_validated_semantic_output(self) -> None:
        async def semantic_router(message, context):
            self.assertEqual(message, "分析一下 DouDou 的情况")
            self.assertIsNone(context)
            return {
                "route": "household",
                "reason": "specific registered pet",
                "execution": "single",
                "household_query": message,
            }

        decision = asyncio.run(
            HybridSupervisorRouter(semantic_router).route("分析一下 DouDou 的情况")
        )

        self.assertEqual(decision.route, "household")

    def test_rejects_unknown_model_route(self) -> None:
        async def semantic_router(message, context):
            del message, context
            return {"route": "payment", "reason": "invalid"}

        with self.assertRaises(ValidationError):
            asyncio.run(HybridSupervisorRouter(semantic_router).route("分析一下"))

    def test_graph_allows_only_one_bounded_specialist_reroute(self) -> None:
        calls: list[str] = []

        async def route(message, context):
            del context
            return RouteDecision(
                route="knowledge",
                reason="initial_route",
                knowledge_query=message,
            )

        async def run_knowledge(message, context):
            del message, context
            calls.append("knowledge")
            return {
                "status": "requires_other_agent",
                "suggested_route": "household",
                "reply": "Need a saved record.",
                "selected_tools": [],
            }

        async def run_household(message, context):
            del message, context
            calls.append("household")
            return {"reply": "Saved record found.", "selected_tools": []}

        async def run_direct(message, context):
            raise AssertionError((message, context))

        async def coordinate(message, household, knowledge):
            raise AssertionError((message, household, knowledge))

        graph = MultiAgentSupervisorGraph(
            route=route,
            run_knowledge=run_knowledge,
            run_household=run_household,
            run_direct=run_direct,
            coordinate=coordinate,
            max_reroutes=1,
        )
        result = asyncio.run(
            graph.ainvoke(
                {
                    "message": "check the saved record",
                    "context": [],
                    "route_history": [],
                    "reroute_count": 0,
                    "specialist_results": {},
                }
            )
        )

        self.assertEqual(calls, ["knowledge", "household"])
        self.assertEqual(result["route_history"], ["knowledge", "household"])
        self.assertEqual(result["reroute_count"], 1)
        self.assertEqual(result["final_result"]["route"], "household")


def test_parallel_specialist_failure_keeps_verified_independent_result():
    from backend.app.services.model_adapter import MCPAgentError

    async def route(*args):
        return RouteDecision(route="both", execution="parallel", reason="fixture")

    async def household(*args):
        return {
            "reply": "Verified household records.",
            "selected_tools": ["list_care_events"],
        }

    async def knowledge(*args):
        raise MCPAgentError("fixture dependency failure")

    async def unexpected(*args):
        raise AssertionError("A partial answer is rendered without another model call.")

    graph = MultiAgentSupervisorGraph(
        route=route,
        run_knowledge=knowledge,
        run_household=household,
        run_direct=unexpected,
        coordinate=unexpected,
    )
    result = asyncio.run(graph.ainvoke({"message": "test records and references"}))[
        "final_result"
    ]
    assert result["specialist_statuses"] == {
        "household": "SUCCESS",
        "knowledge": "FAILED",
    }
    assert "Verified household records." in result["reply"]
    assert "fixture dependency failure" not in result["reply"]


def test_timed_out_branch_keeps_the_other_branch_evidence():
    async def route(*args):
        return RouteDecision(route="both", execution="parallel", reason="fixture")

    async def household(*args):
        await asyncio.Event().wait()

    async def knowledge(*args):
        return {"reply": "Verified reference.", "selected_tools": ["search_knowledge"]}

    async def unexpected(*args):
        raise AssertionError(
            "A completed branch can be delivered without coordination."
        )

    graph = MultiAgentSupervisorGraph(
        route=route,
        run_household=household,
        run_knowledge=knowledge,
        run_direct=unexpected,
        coordinate=unexpected,
        timeout_seconds=0.3,
    )
    result = asyncio.run(graph.ainvoke({"message": "fixture"}))["final_result"]
    assert result["specialist_statuses"] == {
        "household": "TIMED_OUT",
        "knowledge": "SUCCESS",
    }
    assert "Verified reference." in result["reply"]
    assert result["selected_tools"] == ["search_knowledge"]


def test_sequential_route_skips_missing_dependency():
    async def route(*args):
        return RouteDecision(
            route="both", execution="household_then_knowledge", reason="fixture"
        )

    async def household(*args):
        return {"reply": "No records.", "tool_results": []}

    async def unexpected(*args):
        raise AssertionError("The prerequisite did not produce a record.")

    graph = MultiAgentSupervisorGraph(
        route=route,
        run_household=household,
        run_knowledge=unexpected,
        run_direct=unexpected,
        coordinate=unexpected,
    )
    result = asyncio.run(graph.ainvoke({"message": "fixture"}))["final_result"]
    assert result["specialist_statuses"] == {
        "household": "MISSING_EVIDENCE",
        "knowledge": "SKIPPED_DEPENDENCY",
    }


def test_sequential_handoff_exposes_record_references_without_free_text():
    async def route(*args):
        return RouteDecision(
            route="both", execution="household_then_knowledge", reason="fixture"
        )

    async def household(*args):
        return {
            "reply": "private-summary",
            "tool_results": [
                (
                    "list_pets",
                    [
                        {"id": "pet-1", "species": "cat", "address": "private-address"},
                        {"id": "pet-2", "species": "dog"},
                    ],
                ),
                (
                    "list_care_events",
                    {
                        "events": [
                            {
                                "id": "event-1",
                                "pet_id": "pet-1",
                                "occurred_at": "2026-12-11T18:46:00+08:00",
                                "event_type": "feeding",
                                "description": "private-note",
                            }
                        ]
                    },
                ),
            ],
        }

    async def knowledge(query, context):
        content = context[-1]["content"]
        assert "event-1" in content and "feeding" in content
        assert "pet-1" in content and "2026-12-11T10:46:00+00:00" in content
        assert '"species":["cat"]' in content and "pet-2" not in content
        assert "private-summary" not in content and "private-note" not in content
        assert "private-address" not in content and "private-history" not in str(
            context
        )
        return {"reply": "reference"}

    async def coordinate(*args):
        return "joined"

    graph = MultiAgentSupervisorGraph(
        route=route,
        run_household=household,
        run_knowledge=knowledge,
        run_direct=coordinate,
        coordinate=coordinate,
    )
    assert (
        asyncio.run(
            graph.ainvoke(
                {
                    "message": "query",
                    "context": [{"role": "user", "content": "private-history"}],
                }
            )
        )["final_result"]["reply"]
        == "joined"
    )


if __name__ == "__main__":
    unittest.main()
