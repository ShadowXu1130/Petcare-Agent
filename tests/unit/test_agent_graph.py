import asyncio
import unittest

from backend.app.agent.react_graph import BoundedReActGraph, SpecialistExecutionGraph


class AgentGraphTests(unittest.TestCase):
    def test_map_receipt_changes_do_not_turn_same_poi_into_new_progress(self):
        first = {
            "results": [
                {"poi_id": "place-1", "checked_at": "10:00", "address": "fixture"}
            ]
        }
        second = {
            "results": [
                {"poi_id": "place-1", "checked_at": "10:01", "address": "fixture"}
            ]
        }
        self.assertEqual(
            BoundedReActGraph._evidence_fingerprints("search_vet_clinics", first),
            BoundedReActGraph._evidence_fingerprints("search_vet_clinics", second),
        )

    def test_cancelled_run_skips_model_and_uses_fallback_node(self) -> None:
        async def call_model(messages, tool_choice):
            raise AssertionError((messages, tool_choice))

        async def execute_tools(requested_calls, requested_count):
            raise AssertionError((requested_calls, requested_count))

        def finalize(message, selected_tools, tool_outputs):
            raise AssertionError((message, selected_tools, tool_outputs))

        def fallback(message, selected_tools, tool_outputs):
            del message, selected_tools, tool_outputs
            return {"reply": "cancelled", "selected_tools": []}

        graph = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            fallback=fallback,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        result = asyncio.run(
            graph.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "stop"}],
                    "cancelled": True,
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(result["stop_reason"], "cancelled")
        self.assertEqual(result["final_result"]["reply"], "cancelled")

    def test_empty_observation_stops_as_no_progress(self) -> None:
        async def call_model(messages, tool_choice):
            del messages, tool_choice
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "empty-call",
                        "type": "function",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                ],
            }

        async def execute_tools(requested_calls, requested_count):
            del requested_calls
            return [], [], [], requested_count

        def finalize(message, selected_tools, tool_outputs):
            del message, selected_tools, tool_outputs
            return {"reply": "no progress", "selected_tools": []}

        graph = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        result = asyncio.run(
            graph.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "list"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(result["stop_reason"], "no_progress")

    def test_distinct_failed_arguments_do_not_reset_progress(self):
        model_calls = []
        executed = []

        async def call_model(messages, tool_choice):
            del messages, tool_choice
            model_calls.append(len(model_calls) + 1)
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"call-{model_calls[-1]}",
                        "function": {
                            "name": "list_pets",
                            "arguments": f'{{"limit":{-model_calls[-1]}}}',
                        },
                    }
                ],
            }

        async def execute_tools(calls, count):
            executed.extend(calls)
            return (
                [{"role": "tool", "tool_call_id": calls[0]["id"], "content": "{}"}],
                [],
                [
                    (
                        "list_pets",
                        {
                            "error": "invalid_arguments",
                            "retryable": True,
                            "fields": [str(count)],
                        },
                    )
                ],
                count + 1,
            )

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=lambda *args: {"reply": "unavailable"},
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        state = asyncio.run(
            react.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "List pets"}],
                }
            )
        )
        self.assertEqual(len(executed), 2)
        self.assertEqual(state["tool_error_counts"], {"list_pets:invalid_arguments": 2})
        self.assertEqual(state["no_progress_rounds"], 2)
        self.assertEqual(state["stop_reason"], "no_progress")

    def test_supervisor_routes_knowledge_turn_through_bounded_react_loop(self) -> None:
        model_calls = []
        tool_calls = []

        async def call_model(messages, tool_choice):
            model_calls.append((list(messages), tool_choice))
            if any(message["role"] == "tool" for message in messages):
                return {"role": "assistant", "content": "依据：护理手册 > 饮水"}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "search-1",
                        "type": "function",
                        "function": {
                            "name": "search_knowledge",
                            "arguments": '{"query":"猫咪饮水"}',
                        },
                    }
                ],
            }

        async def execute_tools(requested_calls, requested_count):
            tool_calls.extend(requested_calls)
            return (
                [
                    {
                        "role": "tool",
                        "tool_call_id": "search-1",
                        "content": '{"results":[]}',
                    }
                ],
                ["search_knowledge"],
                [("search_knowledge", {"results": []})],
                requested_count + 1,
            )

        def finalize(message, selected_tools, tool_outputs):
            return {
                "reply": message["content"],
                "selected_tools": selected_tools,
                "tool_results": tool_outputs,
            }

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="required",
            max_tool_calls=3,
        )
        supervisor = SpecialistExecutionGraph(react_graph=react, specialist="knowledge")
        result = asyncio.run(
            supervisor.ainvoke(
                {
                    "messages": [{"role": "user", "content": "查护理资料"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(result["specialist"], "knowledge")
        self.assertEqual(result["final_result"]["reply"], "依据：护理手册 > 饮水")
        self.assertEqual(result["final_result"]["selected_tools"], ["search_knowledge"])
        self.assertEqual([choice for _, choice in model_calls], ["required", "auto"])
        self.assertEqual(len(tool_calls), 1)

    def test_react_loop_stops_at_tool_call_budget(self) -> None:
        model_messages = []

        async def call_model(messages, tool_choice):
            model_messages.append(list(messages))
            del tool_choice
            call_count = 3 if len(model_messages) == 1 else 1
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"repeat-{index}",
                        "type": "function",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                    for index in range(call_count)
                ],
            }

        async def execute_tools(requested_calls, requested_count):
            return (
                [
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "[]",
                    }
                    for call in requested_calls[: 3 - requested_count]
                ],
                ["list_pets"],
                [("list_pets", []) for _ in requested_calls[: 3 - requested_count]],
                min(3, requested_count + len(requested_calls)),
            )

        def finalize(message, selected_tools, tool_outputs):
            del message
            return {
                "reply": "budget reached",
                "selected_tools": selected_tools,
                "tool_results": tool_outputs,
            }

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        result = asyncio.run(
            react.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "列出宠物"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(result["requested_tool_call_count"], 3)
        self.assertEqual(len(result["tool_outputs"]), 3)
        self.assertEqual(result["final_result"]["reply"], "budget reached")
        self.assertEqual(len(model_messages[1][-4]["tool_calls"]), 3)
        self.assertEqual(result["stop_reason"], "tool_call_budget")

    def test_react_loop_rejects_an_over_budget_batch_before_execution(self) -> None:
        executed = []

        async def call_model(messages, tool_choice):
            del messages, tool_choice
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"call-{index}",
                        "type": "function",
                        "function": {"name": "list_pets", "arguments": "{}"},
                    }
                    for index in range(4)
                ],
            }

        async def execute_tools(requested_calls, requested_count):
            executed.extend(requested_calls)
            raise AssertionError(requested_count)

        def finalize(message, selected_tools, tool_outputs):
            del message, selected_tools, tool_outputs
            return {"reply": "budget rejected", "selected_tools": []}

        graph = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        result = asyncio.run(
            graph.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "批量调用"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(executed, [])
        self.assertEqual(result["requested_tool_call_count"], 0)
        self.assertEqual(result["stop_reason"], "tool_call_budget")

    def test_react_loop_stops_on_repeated_semantic_call(self) -> None:
        executions = []

        async def call_model(messages, tool_choice):
            del messages, tool_choice
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"provider-id-{len(executions)}",
                        "type": "function",
                        "function": {
                            "name": "list_pets",
                            "arguments": '{"limit": 5}',
                        },
                    }
                ],
            }

        async def execute_tools(requested_calls, requested_count):
            executions.extend(requested_calls)
            return (
                [
                    {
                        "role": "tool",
                        "tool_call_id": requested_calls[0]["id"],
                        "content": "[]",
                    }
                ],
                ["list_pets"],
                [("list_pets", [])],
                requested_count + 1,
            )

        def finalize(message, selected_tools, tool_outputs):
            del message, tool_outputs
            return {"reply": "stopped", "selected_tools": selected_tools}

        graph = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        result = asyncio.run(
            graph.graph.ainvoke(
                {
                    "messages": [{"role": "user", "content": "列出宠物"}],
                    "requested_tool_call_count": 0,
                    "selected_tools": [],
                    "tool_outputs": [],
                }
            )
        )

        self.assertEqual(len(executions), 1)
        self.assertEqual(result["stop_reason"], "repeated_tool_request")

    def test_supervisor_enforces_total_deadline(self) -> None:
        async def call_model(messages, tool_choice):
            del messages, tool_choice
            await asyncio.sleep(0.05)
            return {"role": "assistant", "content": "late"}

        async def execute_tools(requested_calls, requested_count):
            raise AssertionError((requested_calls, requested_count))

        def finalize(message, selected_tools, tool_outputs):
            raise AssertionError((message, selected_tools, tool_outputs))

        react = BoundedReActGraph(
            call_model=call_model,
            execute_tools=execute_tools,
            finalize=finalize,
            initial_tool_choice="auto",
            max_tool_calls=3,
        )
        supervisor = SpecialistExecutionGraph(
            react_graph=react,
            specialist="records",
            timeout_seconds=0.01,
        )

        with self.assertRaises(TimeoutError):
            asyncio.run(
                supervisor.ainvoke(
                    {
                        "messages": [{"role": "user", "content": "超时"}],
                        "requested_tool_call_count": 0,
                        "selected_tools": [],
                        "tool_outputs": [],
                    }
                )
            )


if __name__ == "__main__":
    unittest.main()
