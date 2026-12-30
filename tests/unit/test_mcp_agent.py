import asyncio
import json
import logging
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
from backend.app.agent.supervisor import RouteDecision

from backend.app.services.mcp_agent import (
    MCPAgentNotConfigured,
    MCPAgentError,
    MCPToolCallingAgent,
    ModelTransportError,
)
from backend.app.services.mcp_client import MCPClientError
from backend.app.tools.knowledge import SearchKnowledgeInput


class FakeMCPClient:
    def __init__(self, tools: list[dict] | None = None) -> None:
        self.tools = tools or [
            {
                "name": "list_pets",
                "description": "List pets in the current household.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "list_care_events",
                "description": "List care events, optionally filtered by pet.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"pet_name": {"type": "string"}},
                },
            },
            {
                "name": "confirm_care_event",
                "description": "Save a pending event.",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]
        self.calls: list[dict] = []

    async def list_tools(self, *, api_key: str) -> dict:
        self.list_api_key = api_key
        return {"tools": self.tools}

    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        self.calls.append({"api_key": api_key, "name": name, "arguments": arguments})
        return {
            "isError": False,
            "structuredContent": {
                "result": [
                    {
                        "pet_name": "DouDou",
                        "event_type": "feeding",
                        "description": "半包罐头",
                    }
                ]
            },
        }


class SessionFakeMCPClient(FakeMCPClient):
    def __init__(self) -> None:
        super().__init__()
        self.session_count = 0
        self.list_count = 0

    @asynccontextmanager
    async def request_session(self, *, api_key: str):
        self.session_count += 1
        self.session_api_key = api_key
        yield self

    async def list_tools(self, *, api_key: str) -> dict:
        self.list_count += 1
        return await super().list_tools(api_key=api_key)


class FailingToolMCPClient(FakeMCPClient):
    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        del api_key, name, arguments
        raise MCPClientError("private dependency detail")


class ContentOnlyFakeMCPClient(FakeMCPClient):
    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        self.calls.append({"api_key": api_key, "name": name, "arguments": arguments})
        return {
            "isError": False,
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        [
                            {
                                "pet_name": "DouDou",
                                "event_type": "feeding",
                                "occurred_at": "2026-12-11T18:46:00+08:00",
                                "description": "吃了半包罐头",
                                "quantity": None,
                            }
                        ],
                        ensure_ascii=False,
                    ),
                }
            ],
        }


class FakeModelAgent(MCPToolCallingAgent):
    def __init__(self, *, mcp_client: FakeMCPClient, responses: list[dict]) -> None:
        super().__init__(
            mcp_client=mcp_client,
            base_url="https://model.example/v1",
            model="test-model",
            api_key="test-model-key",
            checkpointing=False,
        )
        self.responses = responses
        self.requests: list[dict] = []

    async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
        self.requests.append(
            {"messages": messages, "tools": tools, "tool_choice": tool_choice}
        )
        return self.responses.pop(0)


class EmptyStreamModelAgent(FakeModelAgent):
    async def _stream_chat_completion(self, messages):
        if False:
            yield ""
        raise MCPAgentError("The model provider returned an empty streaming answer.")


class KnowledgeFakeMCPClient(FakeMCPClient):
    def __init__(self) -> None:
        super().__init__(
            tools=[
                {
                    "name": "search_knowledge",
                    "description": "Search indexed pet-care documents.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                }
            ]
        )

    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        self.calls.append({"api_key": api_key, "name": name, "arguments": arguments})
        return {
            "isError": False,
            "structuredContent": {
                "result": {
                    "results": [
                        {
                            "source_id": "fixture-clinic-note-17",
                            "citation": "Sample clinic note > Visit",
                            "text": "Fictional fixture text.",
                        }
                    ]
                }
            },
        }


class FailingModelAgent(FakeModelAgent):
    async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
        raise MCPAgentError("Model failure includes a private credential sentinel")


class UnsupportedKnowledgeStreamAgent(FakeModelAgent):
    async def _chat_completion(self, messages, **kwargs):
        if any(message["role"] == "tool" for message in messages):
            return response_message(
                {
                    "role": "assistant",
                    "content": (
                        "根据知识库中的资料（来源：Sample clinic note > Visit），"
                        "内容记录了体重 4.2 公斤，但没有提及疫苗品牌。"
                    ),
                }
            )
        return await super()._chat_completion(messages, **kwargs)


class CitedKnowledgeStreamAgent(FakeModelAgent):
    async def _chat_completion(self, messages, **kwargs):
        if any(message["role"] == "tool" for message in messages):
            return response_message(
                {"role": "assistant", "content": "依据：Sample clinic note > Visit"}
            )
        return await super()._chat_completion(messages, **kwargs)


class CombinedSpecialistMCPClient(FakeMCPClient):
    def __init__(self) -> None:
        super().__init__(
            tools=[
                {
                    "name": "list_pets",
                    "description": "List pets.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "list_care_events",
                    "description": "List care events.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "search_knowledge",
                    "description": "Search references.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
            ]
        )

    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        self.calls.append({"api_key": api_key, "name": name, "arguments": arguments})
        if name == "search_knowledge":
            result = {
                "results": [
                    {
                        "source_id": "feeding-guide",
                        "citation": "Feeding Guide > Frequency",
                        "text": "Use an age-appropriate feeding schedule.",
                    }
                ]
            }
        else:
            result = [{"pet_name": "DouDou", "event_type": "feeding"}]
        return {"isError": False, "structuredContent": {"result": result}}


class MultiAgentTestAgent(MCPToolCallingAgent):
    def __init__(self, mcp_client: CombinedSpecialistMCPClient) -> None:
        super().__init__(
            mcp_client=mcp_client,
            base_url="https://model.example/v1",
            model="test-model",
            api_key="test-key",
            checkpointing=False,
        )
        self.tool_menus: dict[str, set[str]] = {}

    async def _run_model_completion(
        self, messages, *, request_id, tools=None, tool_choice=None
    ):
        del request_id, tool_choice
        system = messages[0]["content"]
        if "coordinate two PetCare specialist" in system:
            return response_message(
                {
                    "role": "assistant",
                    "content": "护理记录与喂食资料已分别核对。",
                }
            )
        specialist = "knowledge" if "Knowledge Agent" in system else "household"
        self.tool_menus[specialist] = {
            tool["function"]["name"] for tool in (tools or [])
        }
        if any(message["role"] == "tool" for message in messages):
            content = (
                "依据：Feeding Guide > Frequency"
                if specialist == "knowledge"
                else "DouDou 有喂食记录。"
            )
            return response_message({"role": "assistant", "content": content})
        name = "search_knowledge" if specialist == "knowledge" else "list_care_events"
        return response_message(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": f"{specialist}-call",
                        "type": "function",
                        "function": {"name": name, "arguments": "{}"},
                    }
                ],
            }
        )


def response_message(message: dict) -> dict:
    return {"choices": [{"message": message}]}


class MCPToolCallingAgentTests(unittest.TestCase):
    def test_truncated_tool_call_never_executes_and_retry_starts_from_original_turn(
        self,
    ):
        def offer(call_id, finish_reason):
            result = response_message(
                {
                    "role": "assistant",
                    "content": "partial sentinel"
                    if finish_reason == "length"
                    else None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "function": {
                                "name": "list_care_events",
                                "arguments": "{}",
                            },
                        }
                    ],
                }
            )
            result["choices"][0]["finish_reason"] = finish_reason
            return result

        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                client = FakeMCPClient()
                agent = FakeModelAgent(
                    mcp_client=client,
                    responses=[
                        offer("partial", "length"),
                        offer("complete", "tool_calls"),
                    ],
                )

                async def run():
                    if streaming:
                        return "".join(
                            [
                                event["text"]
                                async for event in agent.answer_stream(
                                    "最近有哪些护理记录？", household_api_key="fixture"
                                )
                                if event["event"] == "token"
                            ]
                        )
                    return (
                        await agent.answer(
                            "最近有哪些护理记录？", household_api_key="fixture"
                        )
                    )["reply"]

                reply = asyncio.run(run())
                self.assertIn("半包罐头", reply)
                self.assertEqual(len(client.calls), 1)
                self.assertEqual(len(agent.requests), 2)
                self.assertNotIn("partial sentinel", json.dumps(agent.requests[1]))

        client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[offer("partial", "length"), offer("still-partial", "length")],
        )
        with self.assertRaises(MCPAgentError):
            asyncio.run(
                agent.answer("最近有哪些护理记录？", household_api_key="fixture")
            )
        self.assertEqual(client.calls, [])
        self.assertEqual(len(agent.requests), 2)

    def test_care_records_do_not_deliver_model_reworded_quantities(self):
        first = response_message(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "care",
                        "function": {
                            "name": "list_care_events",
                            "arguments": '{"pet_name":"DouDou"}',
                        },
                    }
                ],
            }
        )
        wrong = response_message({"role": "assistant", "content": "吃了两包罐头"})

        class WrongQuantityAgent(FakeModelAgent):
            async def _stream_chat_completion(self, messages):
                yield "吃了两包罐头"

        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                agent = WrongQuantityAgent(
                    mcp_client=FakeMCPClient(), responses=[first, wrong]
                )

                async def run():
                    if streaming:
                        return "".join(
                            [
                                event["text"]
                                async for event in agent.answer_stream(
                                    "DouDou 最近有哪些护理记录？",
                                    household_api_key="fixture",
                                )
                                if event["event"] == "token"
                            ]
                        )
                    return (
                        await agent.answer(
                            "DouDou 最近有哪些护理记录？", household_api_key="fixture"
                        )
                    )["reply"]

                reply = asyncio.run(run())
                self.assertIn("半包罐头", reply)
                self.assertNotIn("两包", reply)

    def test_named_care_with_history_leaves_tool_planning_to_the_provider(self):
        lookup = response_message(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "provider-care-lookup",
                        "function": {
                            "name": "list_care_events",
                            "arguments": '{"pet_name":"DouDou"}',
                        },
                    }
                ],
            }
        )
        agent = FakeModelAgent(
            mcp_client=FakeMCPClient(),
            responses=[
                lookup,
                response_message({"role": "assistant", "content": "已查到记录。"}),
            ],
        )
        result = asyncio.run(
            agent.answer(
                "列出 DouDou 最近的护理记录。",
                household_api_key="fixture",
                context=[
                    {"role": "user", "content": "这个家庭有哪些宠物？"},
                    {"role": "assistant", "content": "有 DouDou。"},
                ],
                _specialist="household",
            )
        )
        self.assertIn("半包罐头", result["reply"])
        self.assertFalse(
            any(item["role"] == "tool" for item in agent.requests[0]["messages"])
        )
        self.assertIn(
            "provider-care-lookup",
            [item.get("tool_call_id") for item in agent.requests[1]["messages"]],
        )

    def test_truncated_final_model_response_falls_back_to_retrieved_care_records(self):
        lookup = response_message(
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "care",
                        "function": {
                            "name": "list_care_events",
                            "arguments": '{"pet_name":"DouDou"}',
                        },
                    }
                ],
            }
        )
        truncated = {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "两包"},
                    "finish_reason": "length",
                }
            ]
        }
        agent = FakeModelAgent(
            mcp_client=FakeMCPClient(), responses=[lookup, truncated, truncated]
        )
        reply = asyncio.run(
            agent.answer("DouDou 最近有哪些护理记录？", household_api_key="fixture")
        )["reply"]
        self.assertIn("半包", reply)
        self.assertNotIn("两包", reply)
        self.assertEqual(len(agent.requests), 3)

    def test_supervisor_retries_whole_json_instead_of_extracting_inner_object(self):
        agent = FakeModelAgent(
            mcp_client=FakeMCPClient(),
            responses=[
                response_message(
                    {"role": "assistant", "content": '{"outer": {"route":"direct"}'}
                ),
                response_message(
                    {
                        "role": "assistant",
                        "content": '{"route":"household","reason":"records"}',
                    }
                ),
            ],
        )
        decision = asyncio.run(
            agent._semantic_route("查询", context=None, request_id="route")
        )
        self.assertEqual(decision["route"], "household")
        self.assertEqual(len(agent.requests), 2)

    def test_supervisor_accepts_one_complete_fenced_route(self):
        body = '```json\n{"route":"household","reason":"records"}\n```'
        for prefix, requests in (("", 1), ("Extra prose\n", 2)):
            with self.subTest(prefix=prefix):
                agent = FakeModelAgent(
                    mcp_client=FakeMCPClient(),
                    responses=[
                        response_message(
                            {"role": "assistant", "content": prefix + body}
                        ),
                        response_message({"role": "assistant", "content": body}),
                    ],
                )
                decision = asyncio.run(
                    agent._semantic_route("查询", context=None, request_id="route")
                )
                self.assertEqual(decision["route"], "household")
                self.assertEqual(len(agent.requests), requests)

    def test_completion_retries_only_short_provider_backoffs(self):
        for status, wait, quota_error, attempts in (
            (503, None, False, 2),
            (429, "2", False, 2),
            (429, None, False, 1),
            (429, "30", False, 1),
            (429, "2", True, 1),
        ):
            with self.subTest(status=status, wait=wait):
                request = httpx.Request("POST", "https://model.example/v1")
                response = httpx.Response(
                    status,
                    request=request,
                    headers={"Retry-After": wait} if wait else None,
                    json={"error": {"code": "insufficient_quota"}}
                    if quota_error
                    else None,
                )
                provider_error = ModelTransportError("fixture")
                provider_error.__cause__ = httpx.HTTPStatusError(
                    "fixture provider status", request=request, response=response
                )
                payload = response_message(
                    {"role": "assistant", "content": "fixture answer"}
                )
                model = FakeModelAgent(mcp_client=FakeMCPClient(), responses=[])
                with (
                    patch.object(
                        model,
                        "_chat_completion",
                        new=AsyncMock(side_effect=[provider_error, payload]),
                    ) as invoke,
                    patch(
                        "backend.app.services.mcp_agent.asyncio.sleep", new=AsyncMock()
                    ) as wait_before_retry,
                ):
                    completion = model._run_model_completion(
                        [
                            {"role": "system", "content": "Answer the request."},
                            {"role": "user", "content": "Synthetic request."},
                        ],
                        request_id="retry",
                    )
                    if attempts == 1:
                        with self.assertRaises(ModelTransportError):
                            asyncio.run(completion)
                        wait_before_retry.assert_not_awaited()
                    else:
                        self.assertEqual(asyncio.run(completion), payload)
                        wait_before_retry.assert_awaited_once_with(
                            float(wait) if wait else 0.5
                        )
                    self.assertEqual(invoke.await_count, attempts)

    def test_independent_reads_run_concurrently_with_ordered_tool_feedback(self):
        from backend.app.agent.tool_authorization import TaskScope

        started = []
        ready = asyncio.Event()

        class BatchAgent(FakeModelAgent):
            async def _call_mcp_tool(self, *, name, **kwargs):
                started.append(name)
                if len(started) == 2:
                    ready.set()
                await ready.wait()
                if name == "list_pets":
                    await asyncio.sleep(0.01)
                return {"name": name}

        agent = BatchAgent(mcp_client=FakeMCPClient(), responses=[])
        names = ("list_pets", "search_knowledge")
        calls = [
            {"id": name, "function": {"name": name, "arguments": "{}"}}
            for name in names
        ]

        async def run():
            return await asyncio.wait_for(
                agent._execute_read_batch(
                    calls,
                    0,
                    task_scope=TaskScope(
                        allowed_tools=frozenset(names),
                        granted_permissions=frozenset({"pet:read", "knowledge:read"}),
                    ),
                    original_schemas=dict.fromkeys(names, {"type": "object"}),
                    referenced_sources=None,
                    cache={},
                    knowledge_searches=[],
                    seen_tools=set(),
                    api_key="fixture",
                    request_id="parallel",
                    mcp_client=None,
                ),
                timeout=2,
            )

        messages, selected, outputs, count = asyncio.run(run())
        self.assertEqual(count, 2)
        self.assertEqual(selected, list(names))
        self.assertEqual([name for name, _ in outputs], list(names))
        self.assertEqual([message["tool_call_id"] for message in messages], list(names))

    def test_health_report_instructions_arrive_only_after_tool_call(self):
        def offer(name, arguments):
            return response_message(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": name,
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                }
            )

        client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[
                offer("load_skill", {"skill_id": "pet_health_report"}),
                offer("list_care_events", {"pet_name": "DouDou"}),
                response_message({"role": "assistant", "content": "ready"}),
            ],
        )
        result = asyncio.run(
            agent.answer("生成宠物健康报告", household_api_key="fixture")
        )
        first = json.dumps(agent.requests[0]["messages"], ensure_ascii=False)
        following = json.dumps(agent.requests[1]["messages"], ensure_ascii=False)
        self.assertIn("pet_health_report", first)
        self.assertNotIn("不要把空结果", first)
        self.assertIn("不要把空结果", following)
        self.assertEqual([call["name"] for call in client.calls], ["list_care_events"])
        self.assertIn("半包罐头", result["reply"])

    def test_adaptive_menu_requires_a_second_valid_proposal(self):
        client = FakeMCPClient()
        client.tools.append(
            {
                "name": "summarize_care_events",
                "description": "summary",
                "inputSchema": {"type": "object", "properties": {}},
            }
        )

        def request(call_id):
            return response_message(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "function": {
                                "name": "summarize_care_events",
                                "arguments": "{}",
                            },
                        }
                    ],
                }
            )

        agent = FakeModelAgent(
            mcp_client=client,
            responses=[
                request("offer-1"),
                request("offer-2"),
                response_message({"role": "assistant", "content": "需要补充资料。"}),
            ],
        )
        agent.tool_retriever.top_k = 1
        asyncio.run(
            agent.answer(
                "查询最近的护理记录",
                household_api_key="fixture",
                _specialist="household",
            )
        )
        self.assertNotIn(
            "summarize_care_events",
            [item["function"]["name"] for item in agent.requests[0]["tools"]],
        )
        self.assertIn(
            "summarize_care_events",
            [item["function"]["name"] for item in agent.requests[1]["tools"]],
        )
        self.assertEqual(
            [call["name"] for call in client.calls], ["summarize_care_events"]
        )

    def test_private_history_without_reads_never_delivers_model_guess(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                client = FakeMCPClient()
                agent = FakeModelAgent(
                    mcp_client=client,
                    responses=[
                        response_message(
                            {"role": "assistant", "content": "猜测：昨天喂了两包。"}
                        )
                    ],
                )

                async def run():
                    question = "DouDou 昨天有哪些护理记录？"
                    if streaming:
                        return "".join(
                            [
                                item["text"]
                                async for item in agent.answer_stream(
                                    question, household_api_key="fixture"
                                )
                                if item["event"] == "token"
                            ]
                        )
                    return (await agent.answer(question, household_api_key="fixture"))[
                        "reply"
                    ]

                answer = asyncio.run(run())
                self.assertNotIn("两包", answer)
                self.assertIn("无法核实", answer)
                self.assertEqual(client.calls, [])

    def test_argument_repair_uses_safe_feedback_and_only_executes_valid_call(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                client = FakeMCPClient()
                schema = next(
                    t["inputSchema"]
                    for t in client.tools
                    if t["name"] == "list_care_events"
                )
                schema["properties"]["limit"] = {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                }

                def tool_request(call_id, limit):
                    return response_message(
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": call_id,
                                    "function": {
                                        "name": "list_care_events",
                                        "arguments": json.dumps({"limit": limit}),
                                    },
                                }
                            ],
                        }
                    )

                agent = EmptyStreamModelAgent(
                    mcp_client=client,
                    responses=[
                        tool_request("bad", "PRIVATE_INPUT"),
                        tool_request("fixed", 5),
                        response_message(
                            {"role": "assistant", "content": "有一条喂食记录。"}
                        ),
                    ],
                )

                async def run():
                    question = "最近有哪些护理记录？"
                    if streaming:
                        return [
                            item
                            async for item in agent.answer_stream(
                                question, household_api_key="fixture"
                            )
                        ]
                    return await agent.answer(question, household_api_key="fixture")

                asyncio.run(run())
                feedback = next(
                    m for m in agent.requests[1]["messages"] if m.get("role") == "tool"
                )
                self.assertEqual(feedback["tool_call_id"], "bad")
                self.assertNotIn("PRIVATE_INPUT", feedback["content"])
                error = json.loads(feedback["content"])["error"]
                self.assertEqual(error["error"], "invalid_arguments")
                self.assertEqual(error["fields"], [{"field": "limit", "rule": "type"}])
                self.assertEqual(
                    [call["arguments"] for call in client.calls], [{"limit": 5}]
                )

    def test_duplicate_provider_call_ids_are_rejected_before_execution(self):
        call = {"id": "dup", "function": {"name": "list_pets", "arguments": "{}"}}
        with self.assertRaisesRegex(MCPAgentError, "duplicate"):
            MCPToolCallingAgent._assistant_message(
                response_message({"role": "assistant", "tool_calls": [call, call]})
            )

    def test_read_tool_outside_selected_menu_is_not_executed(self):
        client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "outside-menu",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    }
                ),
                response_message({"role": "assistant", "content": "模型猜测。"}),
            ],
        )
        menu = agent.tool_retriever.retrieve(
            client.tools[:1],
            message="fixture",
            specialist="household",
            allowed_names={"list_pets"},
        )
        with patch.object(agent.tool_retriever, "retrieve", return_value=menu):
            result = asyncio.run(
                agent.answer("查询最近的护理记录", household_api_key="fixture")
            )
        self.assertEqual(client.calls, [])
        self.assertIn("无法核实", result["reply"])
        self.assertEqual(result["tool_results"][0][1]["error"], "tool_not_offered")

    def test_mcp_error_does_not_reuse_payload_as_evidence(self):
        output = MCPToolCallingAgent._tool_result(
            {
                "isError": True,
                "structuredContent": {"result": [{"pet_name": "private error detail"}]},
            }
        )
        self.assertEqual(output, {"error": "tool_execution_failed", "retryable": False})

    def test_knowledge_empty_first_query_can_retrieve_with_a_distinct_query(self):
        class RewriteClient(KnowledgeFakeMCPClient):
            async def call_tool(self, *, api_key, name, arguments):
                result = await super().call_tool(
                    api_key=api_key, name=name, arguments=arguments
                )
                if arguments["query"] == "first":
                    result["structuredContent"]["result"]["results"] = []
                return result

        def tool_request(query):
            return response_message(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": query,
                            "function": {
                                "name": "search_knowledge",
                                "arguments": json.dumps({"query": query}),
                            },
                        }
                    ],
                }
            )

        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                client = RewriteClient()
                agent = FakeModelAgent(
                    mcp_client=client,
                    responses=[
                        tool_request("first"),
                        tool_request("rewritten"),
                        response_message(
                            {
                                "role": "assistant",
                                "content": "依据：Sample clinic note > Visit",
                            }
                        ),
                    ],
                )

                async def run():
                    if not streaming:
                        return (
                            await agent.answer(
                                "知识库里的就诊记录", household_api_key="household-key"
                            )
                        )["reply"]
                    return "".join(
                        [
                            event["text"]
                            async for event in agent.answer_stream(
                                "知识库里的就诊记录", household_api_key="household-key"
                            )
                            if event["event"] == "token"
                        ]
                    )

                self.assertIn("Sample clinic note > Visit", asyncio.run(run()))
                self.assertEqual(
                    [call["arguments"]["query"] for call in client.calls],
                    ["first", "rewritten"],
                )

    def test_knowledge_review_rejects_an_unrecognized_citation(self):
        reply = MCPToolCallingAgent._sanitize_knowledge_answer(
            "知识库怎么说？",
            "根据来源：不存在的文档。",
            [("search_knowledge", {"results": [{"citation": "实际文档"}]})],
        )
        self.assertIn("没有找到", reply)
        self.assertNotIn("不存在的文档", reply)

    def test_single_agent_comparison_uses_union_of_trusted_read_tools(self):
        client = CombinedSpecialistMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[response_message({"role": "assistant", "content": "Fixture"})],
        )
        with patch.object(agent, "_supervised_answer") as supervisor:
            asyncio.run(
                agent.answer(
                    "结合知识库和护理记录",
                    household_api_key="household-key",
                    _specialist="single",
                )
            )
        supervisor.assert_not_called()
        names = {tool["function"]["name"] for tool in agent.requests[0]["tools"]}
        self.assertTrue({"list_care_events", "search_knowledge"} <= names)
        self.assertNotIn("confirm_care_event", names)

    def test_release_profile_can_switch_models_without_exposing_credentials(
        self,
    ) -> None:
        profiles = {
            name: {
                "base_url": "https://example.test/v1",
                "model": name,
                "api_key_env": "TEST_PETCARE_MODEL_KEY",
            }
            for name in ("baseline", "candidate")
        }
        with patch.dict(
            "os.environ",
            {
                "AGENT_MODEL_PROFILES_JSON": json.dumps(profiles),
                "AGENT_ACTIVE_MODEL_PROFILE": "candidate",
                "TEST_PETCARE_MODEL_KEY": "test-secret",
            },
        ):
            candidate = MCPToolCallingAgent()
            with patch.dict("os.environ", {"AGENT_ACTIVE_MODEL_PROFILE": "baseline"}):
                baseline = MCPToolCallingAgent()
        self.assertEqual(candidate.model, "candidate")
        self.assertEqual(baseline.model, "baseline")
        self.assertNotIn("test-secret", json.dumps(candidate.release_manifest()))

    def test_injected_provider_implements_completion_and_streaming(self) -> None:
        class Provider:
            async def complete(self, messages, *, tools=None, tool_choice=None):
                return {
                    "messages": messages,
                    "tools": tools,
                    "tool_choice": tool_choice,
                }

            async def stream(self, messages):
                yield messages[0]["content"]

        agent = MCPToolCallingAgent(api_key="", model_adapter=Provider())
        messages = [{"role": "user", "content": "查询护理记录"}]

        async def run():
            response = await agent._chat_completion(
                messages, tools=[], tool_choice="required"
            )
            chunks = [chunk async for chunk in agent._stream_chat_completion(messages)]
            return response, chunks

        response, chunks = asyncio.run(run())
        self.assertTrue(agent._model_is_configured())
        self.assertEqual(response["tool_choice"], "required")
        self.assertEqual(chunks, ["查询护理记录"])

    def test_tool_dependency_failure_becomes_safe_observation(self) -> None:
        agent = FakeModelAgent(
            mcp_client=FailingToolMCPClient(),
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "failed-care-call",
                                "type": "function",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    }
                ),
                response_message(
                    {
                        "role": "assistant",
                        "content": "暂时无法读取家庭护理记录，请稍后重试。",
                    }
                ),
            ],
        )

        result = asyncio.run(
            agent.answer(
                "最近有哪些护理记录？",
                household_api_key="household-key",
            )
        )

        self.assertIn("暂时无法", result["reply"])
        self.assertEqual(result["selected_tools"], ["list_care_events"])
        self.assertEqual(
            result["tool_results"][0][1]["error"], "dependency_unavailable"
        )

    def test_specialist_reuses_one_request_scoped_mcp_session(self) -> None:
        client = SessionFakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "care-call",
                                "type": "function",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    }
                ),
                response_message(
                    {"role": "assistant", "content": "DouDou 有一条喂食记录。"}
                ),
            ],
        )

        result = asyncio.run(
            agent.answer(
                "DouDou 最近有哪些护理记录？",
                household_api_key="household-key",
                request_id="session-test",
            )
        )

        self.assertEqual(result["route"], "household")
        self.assertEqual(client.session_count, 1)
        self.assertEqual(client.list_count, 1)
        self.assertEqual(len(client.calls), 1)

    def test_supervisor_runs_isolated_specialists_and_coordinates_both(self) -> None:
        client = CombinedSpecialistMCPClient()
        agent = MultiAgentTestAgent(client)

        result = asyncio.run(
            agent.answer(
                "DouDou 最近的喂食频率合理吗？",
                household_api_key="household-key",
                request_id="both-route-test",
            )
        )

        self.assertEqual(result["route"], "both")
        self.assertCountEqual(
            client.calls,
            [
                {
                    "api_key": "household-key",
                    "name": "list_care_events",
                    "arguments": {},
                },
                {
                    "api_key": "household-key",
                    "name": "search_knowledge",
                    "arguments": {},
                },
            ],
        )
        self.assertEqual(
            agent.tool_menus["household"], {"list_pets", "list_care_events"}
        )
        self.assertEqual(
            agent.tool_menus["knowledge"], {"list_pets", "search_knowledge"}
        )
        self.assertEqual(
            result["selected_tools"], ["list_care_events", "search_knowledge"]
        )
        self.assertIn("分别核对", result["reply"])

    def test_streaming_multi_agent_dispatches_one_supervisor_decision(self):
        agent = MultiAgentTestAgent(CombinedSpecialistMCPClient())
        decision = RouteDecision(route="both", execution="parallel", reason="test")

        async def collect():
            return [
                event
                async for event in agent.answer_stream(
                    "DouDou 最近的喂食频率合理吗？",
                    household_api_key="household-key",
                    include_tool_results=True,
                )
            ]

        with patch.object(
            agent, "_supervisor_decision", return_value=decision
        ) as route:
            events = asyncio.run(collect())
        route.assert_awaited_once()
        terminal = [event for event in events if event["event"] == "done"]
        self.assertEqual(len(terminal), 1)
        self.assertEqual(
            terminal[0]["selected_tools"], ["list_care_events", "search_knowledge"]
        )

    def test_knowledge_fallback_never_cites_unverified_retrieved_passages(self) -> None:
        fallback = MCPToolCallingAgent._knowledge_fallback(
            [
                (
                    "search_knowledge",
                    {
                        "results": [
                            {
                                "citation": "Sample clinic note > Visit",
                                "text": "Routine wellness visit. Recorded a weight.",
                            }
                        ]
                    },
                )
            ],
            message="What vaccine brand did Mochi receive?",
        )

        self.assertIsNotNone(fallback)
        self.assertIn("won't cite", fallback)
        self.assertNotIn("Sample clinic note", fallback)

    def test_clinic_lookups_preserve_the_original_question_in_search_variants(self):
        function = {
            "name": "search_knowledge",
            "arguments": json.dumps(
                {
                    "query": "clinic record",
                    "query_variants": ["owner note", "wellness note"],
                    "source_id": "visit-record",
                }
            ),
        }
        schema = SearchKnowledgeInput.model_json_schema()
        for query, keyword in (
            ("样本笔记是不是一次常规健康检查？用知识库内容回答并引用。", "wellness"),
            ("请给出知识库样本笔记中以千克为单位的数值，不用换算，附出处。", "weight"),
        ):
            with self.subTest(query=query):
                arguments, error = MCPToolCallingAgent._tool_parameters(
                    function, schema, None, query
                )
                self.assertIsNone(error)
                self.assertEqual(arguments["query"], "clinic record")
                self.assertEqual(arguments["source_id"], "visit-record")
                self.assertEqual(len(arguments["query_variants"]), 2)
                self.assertIn(query, arguments["query_variants"][0])
                self.assertIn(keyword, arguments["query_variants"][0])

    def test_explicit_weight_lookup_renders_only_the_named_pet_and_verified_value(self):
        citation = "Clinic fixture > Visit"
        results = [
            (
                "search_knowledge",
                {
                    "results": [
                        {
                            "citation": citation,
                            "text": "演示资料记录 Mochi 的体重为 4.2 kg。",
                        }
                    ]
                },
            )
        ]
        for question in (
            "知识库里的 Mochi 就诊记录写了什么体重？请注明来源。",
            "从知识库引用 Mochi 体检时记录的体重。",
            "检索资料，Mochi 在演示体检记录里是 4.2 还是 12.4 公斤？",
            "在演示知识库中核对 4.2 kg 是针对 Mochi 还是 Milo，并引用来源。",
            "请给出知识库样本笔记中以千克为单位的数值，不用换算，附出处。",
        ):
            with self.subTest(question=question):
                reply = MCPToolCallingAgent._sanitize_knowledge_answer(
                    question, f"Mochi 体重为 42 kg。（{citation}）", results
                )
                self.assertIn("4.2 kg", reply)
                self.assertIn(f"来源：{citation}", reply)
        fallback = MCPToolCallingAgent._knowledge_fallback(
            results,
            message="Locate the source document for the 4.2 kg measurement in the knowledge base.",
        )
        self.assertIn(f"Source: {citation}", fallback)
        wrong_amount = MCPToolCallingAgent._recorded_knowledge_reply(
            "查询知识库，哪只宠物的体重被记录为 12.4 kg？",
            results,
        )
        self.assertIsNone(wrong_amount)
        ambiguous = MCPToolCallingAgent._recorded_knowledge_reply(
            "查询知识库，哪只宠物的体重被记录为 4.2 kg？",
            results
            + [
                (
                    "search_knowledge",
                    {
                        "results": [
                            {"citation": "Another note", "text": "Milo weighed 4.2 kg."}
                        ]
                    },
                )
            ],
        )
        self.assertIsNone(ambiguous)
        other = MCPToolCallingAgent._sanitize_knowledge_answer(
            "知识库里的 Milo 就诊记录写了什么体重？",
            "没有记录。",
            results,
        )
        self.assertNotIn("4.2 kg", other)

    def test_visit_category_requires_matching_patient_and_unambiguous_record(self):
        citation = "Mochi sample clinic note > Visit"
        positive = {"citation": citation, "text": "Routine wellness visit."}
        conflicting = {"citation": citation, "text": "Emergency visit."}
        cases = (
            ("知识库是否写明 Mochi 的例行体检？", [positive], True),
            ("从知识库的 Visit 段回答该次就诊是不是例行检查。", [positive], True),
            (
                "样本笔记是不是一次常规健康检查？用知识库内容回答并引用。",
                [positive, {**positive, "citation": "Milo clinic note > Visit"}],
                False,
            ),
            ("知识库是否写明 Milo 的例行体检？", [positive], False),
            ("知识库是否写明 Mochi 的例行体检？", [positive, conflicting], False),
            (
                "知识库是否写明 Mochi 的例行体检？",
                [{**positive, "text": "Not a routine wellness visit."}],
                False,
            ),
        )
        for query, passages, verified in cases:
            with self.subTest(query=query, passages=passages):
                result = MCPToolCallingAgent._sanitize_knowledge_answer(
                    query,
                    "没有找到相关资料。",
                    [("search_knowledge", {"results": passages})],
                )
                self.assertEqual("这是一次例行健康检查" in result, verified)
                if verified:
                    self.assertIn(citation, result)

        self.assertFalse(
            MCPToolCallingAgent._knowledge_claims_supported(
                f"Mochi received vaccination at the clinic. Source: {citation}",
                [{"citation": citation, "text": "Mochi received food at the clinic."}],
            )
        )

    def test_unsupported_knowledge_answer_drops_irrelevant_citation_and_facts(
        self,
    ) -> None:
        agent = FakeModelAgent(
            mcp_client=KnowledgeFakeMCPClient(),
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-unsupported",
                                "type": "function",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": json.dumps(
                                        {"query": "Mochi vaccine brand"}
                                    ),
                                },
                            }
                        ],
                    }
                ),
                response_message(
                    {
                        "role": "assistant",
                        "content": (
                            "根据知识库中的资料（来源：Sample clinic note > Visit），"
                            "记录了体重 4.2 公斤，但没有提及疫苗品牌。"
                        ),
                    }
                ),
            ],
        )

        result = asyncio.run(
            agent.answer(
                "知识库里有没有 Mochi 接种的疫苗品牌？",
                household_api_key="household-key",
                request_id="unsupported-answer-test",
            )
        )

        self.assertIn("没有找到关于这个问题的信息", result["reply"])
        self.assertNotIn("Sample clinic note", result["reply"])
        self.assertNotIn("4.2", result["reply"])
        self.assertEqual(result["selected_tools"], ["search_knowledge"])

    def test_streaming_unsupported_knowledge_answer_does_not_emit_citation_source(
        self,
    ) -> None:
        agent = UnsupportedKnowledgeStreamAgent(
            mcp_client=KnowledgeFakeMCPClient(),
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-stream-unsupported",
                                "type": "function",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": json.dumps(
                                        {"query": "Mochi vaccine brand"}
                                    ),
                                },
                            }
                        ],
                    }
                )
            ],
        )

        async def collect_events() -> list[dict]:
            return [
                event
                async for event in agent.answer_stream(
                    "知识库里有没有 Mochi 接种的疫苗品牌？",
                    household_api_key="household-key",
                    request_id="unsupported-stream-test",
                )
            ]

        events = asyncio.run(collect_events())
        answer = "".join(event["text"] for event in events if event["event"] == "token")
        self.assertIn("没有找到关于这个问题的信息", answer)
        self.assertNotIn("Sample clinic note", answer)
        self.assertNotIn("4.2", answer)
        self.assertNotIn("sources", [event["event"] for event in events])
        self.assertEqual(
            events[-1], {"event": "done", "selected_tools": ["search_knowledge"]}
        )

    def test_streaming_supported_knowledge_answer_emits_matching_source(self) -> None:
        agent = CitedKnowledgeStreamAgent(
            mcp_client=KnowledgeFakeMCPClient(),
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-stream-cited",
                                "type": "function",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": json.dumps(
                                        {"query": "clinic note visit"}
                                    ),
                                },
                            }
                        ],
                    }
                )
            ],
        )

        async def collect_events() -> list[dict]:
            return [
                event
                async for event in agent.answer_stream(
                    "知识库来源是什么？",
                    household_api_key="household-key",
                    request_id="supported-stream-test",
                )
            ]

        events = asyncio.run(collect_events())
        source_event = next(event for event in events if event["event"] == "sources")
        self.assertEqual(
            source_event["sources"][0]["citation"], "Sample clinic note > Visit"
        )
        self.assertEqual(
            events[-1], {"event": "done", "selected_tools": ["search_knowledge"]}
        )

    def test_structured_logs_include_trace_tools_and_source_ids_without_secrets(
        self,
    ) -> None:
        mcp_client = KnowledgeFakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=mcp_client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-knowledge",
                                "type": "function",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": json.dumps(
                                        {"query": "knowledge lookup"}
                                    ),
                                },
                            }
                        ],
                    }
                ),
                response_message({"role": "assistant", "content": "A cited answer."}),
            ],
        )
        agent.api_key = "MODEL_API_SECRET_SENTINEL"

        with self.assertLogs("backend.app.services.mcp_agent", logging.INFO) as logs:
            result = asyncio.run(
                agent.answer(
                    "请查询知识库来源",
                    household_api_key="HOUSEHOLD_API_SECRET_SENTINEL",
                    request_id="trace-test-001",
                )
            )

        events = [json.loads(record.getMessage()) for record in logs.records]
        mcp_event = next(
            event
            for event in events
            if event.get("event") == "agent_mcp_call"
            and event.get("tool_name") == "search_knowledge"
        )
        self.assertEqual(result["selected_tools"], ["search_knowledge"])
        self.assertEqual(mcp_event["request_id"], "trace-test-001")
        self.assertEqual(mcp_event["source_ids"], ["fixture-clinic-note-17"])
        self.assertEqual(mcp_event["result_count"], 1)
        self.assertGreaterEqual(mcp_event["duration_ms"], 0)
        self.assertTrue(
            any(
                event.get("event") == "agent_model_call"
                and event.get("status") == "ok"
                and event.get("request_id") == "trace-test-001"
                for event in events
            )
        )
        serialized_logs = "\n".join(record.getMessage() for record in logs.records)
        self.assertNotIn("HOUSEHOLD_API_SECRET_SENTINEL", serialized_logs)
        self.assertNotIn("MODEL_API_SECRET_SENTINEL", serialized_logs)
        self.assertNotIn("请查询知识库来源", serialized_logs)

    def test_model_call_error_logs_category_without_exception_text(self) -> None:
        agent = FailingModelAgent(
            mcp_client=FakeMCPClient(),
            responses=[],
        )

        with self.assertLogs("backend.app.services.mcp_agent", logging.INFO) as logs:
            with self.assertRaisesRegex(MCPAgentError, "private credential"):
                asyncio.run(
                    agent.answer(
                        "查一下DouDou",
                        household_api_key="HOUSEHOLD_API_SECRET_SENTINEL",
                        request_id="trace-error-002",
                    )
                )

        events = [json.loads(record.getMessage()) for record in logs.records]
        error_event = next(
            event
            for event in events
            if event.get("event") == "agent_model_call"
            and event.get("status") == "error"
        )
        self.assertEqual(error_event["request_id"], "trace-error-002")
        self.assertEqual(error_event["error_category"], "MCPAgentError")
        serialized_logs = "\n".join(record.getMessage() for record in logs.records)
        self.assertNotIn("HOUSEHOLD_API_SECRET_SENTINEL", serialized_logs)
        self.assertNotIn("private credential", serialized_logs)

    def test_stream_uses_first_tool_result_to_choose_next_call(self) -> None:
        class DependentAgent(FakeModelAgent):
            async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
                evidence = [item for item in messages if item["role"] == "tool"]
                if len(evidence) == 2:
                    return response_message({"role": "assistant", "content": "Ready."})
                if evidence:
                    name = "list_care_events"
                    arguments = {
                        "pet_name": json.loads(evidence[0]["content"])["data"][0][
                            "pet_name"
                        ]
                    }
                else:
                    name = "list_pets"
                    arguments = {}
                return response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call-{name}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(arguments),
                                },
                            }
                        ],
                    }
                )

            async def _stream_chat_completion(self, messages):
                evidence = [item for item in messages if item["role"] == "tool"]
                yield json.loads(evidence[-1]["content"])["data"][0]["description"]

        client = FakeMCPClient()
        agent = DependentAgent(mcp_client=client, responses=[])

        async def collect():
            return [
                event
                async for event in agent.answer_stream(
                    "先找我登记的宠物，再查询第一只的护理记录。",
                    household_api_key="household-key",
                    ui_workflows=True,
                )
            ]

        events = asyncio.run(collect())
        self.assertEqual(
            [(call["name"], call["arguments"]) for call in client.calls],
            [("list_pets", {}), ("list_care_events", {"pet_name": "DouDou"})],
        )
        self.assertEqual(
            [event["name"] for event in events if event["event"] == "tool"],
            ["list_pets", "list_care_events"],
        )
        self.assertIn(
            "半包罐头",
            "".join(event["text"] for event in events if event["event"] == "token"),
        )
        self.assertEqual(
            events[-1]["selected_tools"], ["list_pets", "list_care_events"]
        )

    def test_ui_agent_can_answer_directly_with_context_and_pending_draft(self) -> None:
        client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=client,
            responses=[response_message({"role": "assistant", "content": "不客气！"})],
        )

        async def collect():
            return [
                event
                async for event in agent.answer_stream(
                    "谢谢",
                    household_api_key="household-key",
                    context=[{"role": "user", "content": "你好"}],
                    ui_workflows=True,
                    pending_care_draft=True,
                )
            ]

        self.assertEqual(
            asyncio.run(collect()),
            [
                {"event": "token", "text": "不客气！"},
                {"event": "done", "selected_tools": []},
            ],
        )
        self.assertEqual(client.calls, [])
        self.assertIsNone(agent.requests[0]["tool_choice"])

    def test_workflow_handoff_does_not_execute_a_tool_or_invent_an_approval(
        self,
    ) -> None:
        client = FakeMCPClient()
        for workflow, permitted in [
            ("calendar_appointment", True),
            ("continue_care_draft", False),
        ]:
            with self.subTest(workflow=workflow):
                agent = FakeModelAgent(
                    mcp_client=client,
                    responses=[
                        response_message(
                            {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "app-call",
                                        "type": "function",
                                        "function": {
                                            "name": MCPToolCallingAgent.UI_WORKFLOW_TOOL,
                                            "arguments": json.dumps(
                                                {"workflow": workflow}
                                            ),
                                        },
                                    }
                                ],
                            }
                        )
                    ],
                )

                async def collect():
                    return [
                        event
                        async for event in agent.answer_stream(
                            "安排下周的复诊。",
                            household_api_key="household-key",
                            ui_workflows=True,
                        )
                    ]

                if permitted:
                    self.assertEqual(
                        asyncio.run(collect()),
                        [
                            {"event": "workflow", "workflow": workflow},
                            {"event": "done", "selected_tools": []},
                        ],
                    )
                else:
                    with self.assertRaisesRegex(MCPAgentError, "supported workflow"):
                        asyncio.run(collect())
        self.assertEqual(client.calls, [])

    def test_empty_stream_uses_care_history_from_text_content(self) -> None:
        mcp_client = ContentOnlyFakeMCPClient()
        agent = EmptyStreamModelAgent(
            mcp_client=mcp_client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-care-history",
                                "type": "function",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": json.dumps(
                                        {"pet_name": "DouDou", "limit": 5}
                                    ),
                                },
                            }
                        ],
                    }
                ),
                response_message({"role": "assistant", "content": "Enough evidence."}),
            ],
        )

        async def collect_events() -> list[dict]:
            return [
                event
                async for event in agent.answer_stream(
                    "DouDou 最近有哪些护理记录？",
                    household_api_key="household-key",
                )
            ]

        events = asyncio.run(collect_events())

        token_text = "".join(
            event["text"] for event in events if event["event"] == "token"
        )
        self.assertIn("DouDou最近的护理记录", token_text)
        self.assertIn("2026-12-11T18:46:00+08:00", token_text)
        self.assertIn("喂食", token_text)
        self.assertIn("吃了半包罐头", token_text)
        self.assertEqual(
            events[-1], {"event": "done", "selected_tools": ["list_care_events"]}
        )
        bounded = EmptyStreamModelAgent(
            mcp_client=mcp_client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "bounded-care-history",
                                "type": "function",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": json.dumps(
                                        {"pet_name": "DouDou", "limit": 5}
                                    ),
                                },
                            }
                        ],
                    }
                ),
                response_message({"role": "assistant", "content": "Enough evidence."}),
            ],
        )
        bounded.max_request_model_calls = 2
        with patch.object(bounded, "_stream_chat_completion") as extra_stream:
            agent = bounded
            events = asyncio.run(collect_events())
            extra_stream.assert_not_called()
        self.assertEqual(events[-1]["event"], "done")

    def test_model_selects_read_tool_then_answers_from_tool_result(self) -> None:
        mcp_client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=mcp_client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "list_care_events",
                                    "arguments": json.dumps(
                                        {"pet_name": "DouDou", "limit": 5}
                                    ),
                                },
                            }
                        ],
                    }
                ),
                response_message(
                    {
                        "role": "assistant",
                        "content": "DouDou 最近有一条喂食记录：半包罐头。",
                    }
                ),
            ],
        )

        result = asyncio.run(
            agent.answer(
                "DouDou 最近有哪些护理记录？", household_api_key="household-key"
            )
        )

        self.assertEqual(result["selected_tools"], ["list_care_events"])
        self.assertIn("半包罐头", result["reply"])
        self.assertEqual(mcp_client.list_api_key, "household-key")
        self.assertEqual(
            mcp_client.calls[0]["arguments"], {"pet_name": "DouDou", "limit": 5}
        )
        exposed_names = {
            tool["function"]["name"] for tool in agent.requests[0]["tools"]
        }
        self.assertEqual(exposed_names, {"list_pets", "list_care_events"})
        self.assertEqual(agent.requests[0]["tool_choice"], "required")

    def test_model_cannot_call_write_tool_even_if_it_requests_one(self) -> None:
        mcp_client = FakeMCPClient()
        agent = FakeModelAgent(
            mcp_client=mcp_client,
            responses=[
                response_message(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-2",
                                "type": "function",
                                "function": {
                                    "name": "confirm_care_event",
                                    "arguments": "{}",
                                },
                            }
                        ],
                    }
                )
            ],
        )

        with self.assertRaisesRegex(MCPAgentError, "read-only allowlist"):
            asyncio.run(agent.answer("保存这条记录", household_api_key="household-key"))

        self.assertEqual(mcp_client.calls, [])

    def test_agent_requires_model_provider_configuration(self) -> None:
        agent = MCPToolCallingAgent(
            mcp_client=FakeMCPClient(),
            base_url=None,
            model=None,
            api_key="",
        )

        with self.assertRaises(MCPAgentNotConfigured):
            asyncio.run(agent.answer("查一下DouDou", household_api_key="household-key"))


if __name__ == "__main__":
    unittest.main()
