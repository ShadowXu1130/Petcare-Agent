"""Integration coverage for streaming care-history fallback responses."""

import asyncio
import json
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.v1.routes import agent as agent_route
from backend.app.core.security import get_household_id
from backend.app.db import database
from backend.app.schemas.care_event import CareEventCreate
from backend.app.services.care_event_service import CareEventService
from backend.app.services.mcp_agent import (
    MCPAgentError,
    MCPToolCallingAgent,
    ModelTransportError,
)
from backend.app.services.pet_service import PetService


class ContentOnlyMCPClient:
    async def list_tools(self, *, api_key: str) -> dict:
        return {
            "tools": [
                {
                    "name": "list_care_events",
                    "description": "List recent care events for a pet.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"pet_name": {"type": "string"}},
                    },
                }
            ]
        }

    async def call_tool(self, *, api_key: str, name: str, arguments: dict) -> dict:
        events = [
            {
                "pet_name": "DouDou",
                "event_type": "feeding",
                "occurred_at": "2026-12-11T18:46:00+08:00",
                "description": "吃了半包罐头",
                "quantity": None,
            }
        ]
        return {
            "isError": False,
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(events, ensure_ascii=False),
                }
            ],
        }


class EmptyStreamFallbackAgent(MCPToolCallingAgent):
    def __init__(self) -> None:
        super().__init__(
            mcp_client=ContentOnlyMCPClient(),
            base_url="https://model.example/v1",
            model="test-model",
            api_key="test-model-key",
        )

    async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
        if any(message.get("role") == "tool" for message in messages):
            return {
                "choices": [{"message": {"role": "assistant", "content": "Ready."}}]
            }
        return {
            "choices": [
                {
                    "message": {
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
                }
            ]
        }

    async def _stream_chat_completion(self, messages):
        if False:
            yield ""
        raise MCPAgentError("The model provider returned an empty streaming answer.")


class FixedReplyAgent:
    api_key = "test-model-key"

    async def answer(self, message, *, household_api_key, household_id, request_id):
        del message, household_api_key, household_id, request_id
        return {"reply": "A test reply.", "selected_tools": ["list_care_events"]}


class AgentStreamFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        database.initialize_database()

    def test_read_task_resumes_after_a_model_failure_without_repeating_reads(self):
        class CountingMCP(ContentOnlyMCPClient):
            calls = 0

            @asynccontextmanager
            async def request_session(self, *, api_key):
                try:
                    yield self
                except MCPAgentError as exc:
                    raise ExceptionGroup("fixture MCP session shutdown", [exc]) from exc

            async def call_tool(self, **kwargs):
                self.calls += 1
                return await super().call_tool(**kwargs)

        class RecoverableAgent(EmptyStreamFallbackAgent):
            interrupted = False

            async def _chat_completion(self, messages, **kwargs):
                if self.interrupted and any(
                    item.get("role") == "tool" for item in messages
                ):
                    raise ModelTransportError("fixture stopped after reading")
                return await super()._chat_completion(messages, **kwargs)

        first = RecoverableAgent()
        first.checkpointing = True
        first.interrupted = True
        first.mcp_client = CountingMCP()
        second = RecoverableAgent()
        second.checkpointing = True
        second.mcp_client = CountingMCP()
        app = FastAPI()
        app.include_router(agent_route.router, prefix="/agent")
        headers = {"X-API-Key": "read-task-fixture-default-key"}
        other_headers = {"X-API-Key": "read-task-fixture-other-key"}
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                        [
                            {
                                "id": "default",
                                "name": "Fixture",
                                "api_key": headers["X-API-Key"],
                            },
                            {
                                "id": "other",
                                "name": "Other fixture",
                                "api_key": other_headers["X-API-Key"],
                            },
                        ]
                    )
                },
            )
        )
        database.initialize_database()
        with TestClient(app) as client:
            with patch.object(agent_route, "agent", first):
                created = client.post(
                    "/agent/read-tasks",
                    json={
                        "message": "DouDou 最近有哪些护理记录？",
                        "specialist": "household",
                    },
                    headers=headers,
                )
                self.assertEqual(created.status_code, 201, created.text)
                url = f"/agent/read-tasks/{created.json()['id']}"
                interrupted = client.post(f"{url}/advance", headers=headers)
                self.assertEqual(interrupted.status_code, 503, interrupted.text)
                self.assertEqual(first.mcp_client.calls, 1)
            self.assertEqual(client.get(url, headers=other_headers).status_code, 404)
            with patch.object(agent_route, "agent", second):
                recovered = client.post(f"{url}/advance", headers=headers)
                self.assertEqual(recovered.status_code, 200, recovered.text)
                self.assertEqual(
                    recovered.json()["status"], "completed", recovered.text
                )
                self.assertIn("半包罐头", recovered.json()["answer"]["reply"])
                self.assertEqual(second.mcp_client.calls, 0)
                self.assertEqual(
                    client.post(f"{url}/advance", headers=headers).json(),
                    recovered.json(),
                )
            with patch.object(agent_route, "agent", first):
                created = client.post(
                    "/agent/read-tasks",
                    json={
                        "message": "DouDou 最近有哪些护理记录？",
                        "specialist": "household",
                    },
                    headers=headers,
                )
                changed_url = f"/agent/read-tasks/{created.json()['id']}"
                self.assertEqual(
                    client.post(f"{changed_url}/advance", headers=headers).status_code,
                    503,
                )
            second.model = "updated-model"
            with patch.object(agent_route, "agent", second):
                paused = client.post(f"{changed_url}/advance", headers=headers).json()
                self.assertEqual(paused["status"], "paused")
                self.assertEqual(paused["stop_reason"], "incompatible_checkpoint")
                self.assertEqual(second.mcp_client.calls, 0)
            second.model = first.model
            with (
                patch.object(agent_route, "agent", first),
                patch.object(agent_route, "settle_read_task", return_value=False),
            ):
                crash = client.post(
                    "/agent/read-tasks",
                    json={
                        "message": "DouDou 最近有哪些护理记录？",
                        "specialist": "household",
                    },
                    headers=headers,
                )
                crash_id = crash.json()["id"]
                crash_url = f"/agent/read-tasks/{crash_id}"
                self.assertEqual(
                    client.post(f"{crash_url}/advance", headers=headers).status_code,
                    503,
                )
            from sqlalchemy import update
            from backend.app.db.models.supporting import AgentReadTask
            from backend.app.workers.read_task_worker import (
                recover_interrupted_read_tasks,
            )

            with database.repository_connect() as connection:
                connection.execute(
                    update(AgentReadTask)
                    .where(
                        AgentReadTask.household_id == "default",
                        AgentReadTask.id == crash_id,
                    )
                    .values(
                        lease_until=datetime.now(timezone.utc) - timedelta(seconds=1)
                    )
                )
            with patch.object(agent_route, "agent", second):
                asyncio.run(recover_interrupted_read_tasks())
            self.assertEqual(
                client.get(crash_url, headers=headers).json()["status"], "completed"
            )
            self.assertEqual(second.mcp_client.calls, 0)

            with patch.object(agent_route, "agent", first):
                created = client.post(
                    "/agent/read-tasks",
                    json={
                        "message": "DouDou 最近有哪些护理记录？",
                        "specialist": "household",
                    },
                    headers=headers,
                )
                private_url = f"/agent/read-tasks/{created.json()['id']}"
                self.assertEqual(
                    client.post(f"{private_url}/advance", headers=headers).status_code,
                    503,
                )

            saved = agent_route.memories.remember(
                household_id="default",
                namespace="profile",
                memory_key="fixture-removed",
                content="半包罐头",
                tags=[],
            )
            agent_route.memories.forget_by_id(
                household_id="default", memory_id=saved["id"]
            )
            with patch.object(agent_route, "agent", second):
                paused = client.post(f"{private_url}/advance", headers=headers)
            self.assertEqual(paused.status_code, 200)
            self.assertEqual(paused.json()["stop_reason"], "evidence_invalidated")
            self.assertIsNone(paused.json()["answer"])
            self.assertEqual(second.mcp_client.calls, 0)

    def test_tool_artifact_endpoint_uses_authenticated_household(self):
        from fastapi import Header
        from backend.app.services.tool_artifacts import save_tool_artifact

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")

        def household(x_api_key: str = Header()):
            return x_api_key

        app.dependency_overrides[get_household_id] = household
        artifact_id = save_tool_artifact(
            "alpha", "list_pets", {"pets": [{"name": "test"}]}
        )
        with TestClient(app) as client:
            url = f"/api/v1/agent/tool-artifacts/{artifact_id}"
            self.assertEqual(
                client.get(url, headers={"X-API-Key": "beta"}).status_code, 404
            )
            response = client.get(url, headers={"X-API-Key": "alpha"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            self.assertEqual(response.json()["result"]["pets"], [{"name": "test"}])

    def test_asgi_disconnect_cancels_generation_and_persists_status(self):
        class DisconnectAgent(FixedReplyAgent):
            async def answer_stream(self, *args, **kwargs):
                request_ids.append(kwargs["request_id"])
                try:
                    yield {"event": "tool", "name": "list_care_events"}
                    await asyncio.Event().wait()
                finally:
                    stopped.append(True)

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"
        request_ids = []
        stopped = []
        response_frames = []
        path = "/api/v1/agent/chat/stream"

        async def request():
            reading = asyncio.Event()
            delivered_request = False

            async def receive():
                nonlocal delivered_request
                if not delivered_request:
                    delivered_request = True
                    return {
                        "type": "http.request",
                        "body": '{"message":"查询记录"}'.encode(),
                        "more_body": False,
                    }
                await reading.wait()
                return {"type": "http.disconnect"}

            async def send(frame):
                response_frames.append(frame)
                if b"event: tool" in frame.get("body", b""):
                    reading.set()

            await asyncio.wait_for(
                app(
                    {
                        "type": "http",
                        "asgi": {"spec_version": "2.4"},
                        "http_version": "1.1",
                        "scheme": "http",
                        "method": "POST",
                        "path": path,
                        "raw_path": path.encode(),
                        "root_path": "",
                        "query_string": b"",
                        "headers": [
                            (b"x-api-key", b"test-household-key"),
                            (b"content-type", b"application/json"),
                        ],
                    },
                    receive,
                    send,
                ),
                timeout=3,
            )

        with patch.object(agent_route, "agent", DisconnectAgent()):
            asyncio.run(request())
        self.assertEqual(stopped, [True])
        self.assertFalse(
            any(b"event: done" in frame.get("body", b"") for frame in response_frames)
        )
        entry = agent_route.conversations.get(request_ids[0], household_id="default")
        self.assertEqual(entry["status"], "cancelled")
        self.assertTrue(entry["draft"]["chat_cancelled"])
        self.assertNotIn("agent_answer", entry["draft"])
        with TestClient(app) as client:
            replay = client.get(
                f"{path}/{request_ids[0]}", headers={"Last-Event-ID": "1"}
            )
        self.assertEqual(replay.status_code, 200)
        self.assertIn("stream_interrupted", replay.text)
        self.assertNotIn("event: tool", replay.text)

    def test_replay_returns_only_unacknowledged_events_to_the_owner(self):
        from fastapi import Header

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")

        def household(x_api_key: str = Header()):
            return x_api_key

        app.dependency_overrides[get_household_id] = household
        with (
            patch.object(agent_route, "agent", EmptyStreamFallbackAgent()),
            TestClient(app) as client,
        ):
            url = "/api/v1/agent/chat/stream"
            initial = client.post(
                url,
                headers={"X-API-Key": "default"},
                json={
                    "message": "DouDou 最近有哪些护理记录？",
                },
            )
            self.assertEqual(initial.status_code, 200)
            url += f"/{initial.headers['X-Request-ID']}"
            frames = initial.text.rstrip().split("\n\n")
            final_cursor = frames[-1].splitlines()[0].removeprefix("id: ")
            headers = {
                "X-API-Key": "default",
                "Last-Event-ID": str(int(final_cursor) - 1),
            }
            replay = client.get(url, headers=headers)
            self.assertEqual(replay.text.rstrip(), frames[-1])
            self.assertIn("event: done", replay.text)
            self.assertEqual(
                client.get(
                    url, headers={**headers, "Last-Event-ID": final_cursor}
                ).text,
                "",
            )
            self.assertEqual(
                client.get(url, headers={**headers, "X-API-Key": "other"}).status_code,
                404,
            )

    def test_follow_up_restores_only_selected_history(self) -> None:
        seen_contexts = []

        class OfflineAgent(FixedReplyAgent):
            async def answer(
                self,
                message,
                *,
                household_api_key,
                household_id,
                request_id,
                context=(),
            ):
                del household_api_key, household_id, request_id
                seen_contexts.append(list(context))
                return {"reply": "Test reply", "selected_tools": ["search_knowledge"]}

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        household = "default"
        app.dependency_overrides[get_household_id] = lambda: household
        url = "/api/v1/agent/chat"
        headers = {"X-API-Key": "test-household-key"}

        with patch.object(agent_route, "agent", OfflineAgent()):
            with TestClient(app) as client:
                mochi = client.post(
                    url,
                    headers=headers,
                    json={"message": "Mochi 上次体检的体重是多少？"},
                )
                milo = client.post(
                    url, headers=headers, json={"message": "Milo 上次记录是什么？"}
                )

            with TestClient(app) as reopened:
                for previous, pet in ((mochi, "Mochi"), (milo, "Milo")):
                    turn_id = previous.headers["x-request-id"]
                    payload = {
                        "message": "那次还记录了什么？",
                        "parent_turn_id": turn_id,
                    }
                    follow_up = reopened.post(url, headers=headers, json=payload)
                    self.assertEqual(follow_up.status_code, 200)
                    self.assertEqual(
                        [entry["role"] for entry in seen_contexts[-1]],
                        ["user", "assistant"],
                    )
                    self.assertTrue(seen_contexts[-1][0]["content"].startswith(pet))

                household = "other"
                denied = reopened.post(url, headers=headers, json=payload)
                self.assertEqual(denied.status_code, 404)

        self.assertEqual(seen_contexts[:2], [[], []])
        self.assertEqual(len(seen_contexts), 4)

    def test_non_streaming_endpoint_returns_request_id_and_logs_completion(
        self,
    ) -> None:
        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"

        with patch.object(agent_route, "agent", FixedReplyAgent()):
            with self.assertLogs(
                "backend.app.api.v1.routes.agent", level="INFO"
            ) as logs:
                with TestClient(app) as client:
                    response = client.post(
                        "/api/v1/agent/chat",
                        headers={"X-API-Key": "test-household-key"},
                        json={"message": "sensitive prompt sentinel"},
                    )

        self.assertEqual(response.status_code, 200)
        request_id = response.headers["x-request-id"]
        request_event = next(
            json.loads(record.getMessage())
            for record in logs.records
            if json.loads(record.getMessage()).get("event") == "agent_request"
        )
        self.assertEqual(request_event["request_id"], request_id)
        self.assertEqual(request_event["selected_tools"], ["list_care_events"])
        self.assertGreaterEqual(request_event["duration_ms"], 0)
        serialized_logs = "\n".join(record.getMessage() for record in logs.records)
        self.assertNotIn("test-household-key", serialized_logs)
        self.assertNotIn("sensitive prompt sentinel", serialized_logs)

    def test_stream_endpoint_forwards_agent_workflow_without_creating_an_action(
        self,
    ) -> None:
        class CalendarWorkflowAgent(EmptyStreamFallbackAgent):
            async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
                return {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "calendar-form",
                                        "type": "function",
                                        "function": {
                                            "name": self.UI_WORKFLOW_TOOL,
                                            "arguments": '{"workflow":"calendar_appointment"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"
        with patch.object(agent_route, "agent", CalendarWorkflowAgent()):
            with TestClient(app) as client:
                json_response = client.post(
                    "/api/v1/agent/chat",
                    headers={"X-API-Key": "test-household-key"},
                    json={"message": "安排一次复诊并加到日历", "ui_workflows": True},
                )
                response = client.post(
                    "/api/v1/agent/chat/stream",
                    headers={"X-API-Key": "test-household-key"},
                    json={"message": "安排一次复诊并加到日历", "ui_workflows": True},
                )
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(
            json_response.json()["handoff"]["workflow"], "calendar_appointment"
        )
        self.assertEqual(json_response.json()["handoff"]["status"], "paused")
        self.assertEqual(response.status_code, 200)
        self.assertIn("event: workflow", response.text)
        self.assertIn('"workflow": "calendar_appointment"', response.text)
        self.assertIn('"status": "paused"', response.text)
        self.assertIn("event: done", response.text)
        request_id = response.headers["x-request-id"]
        with TestClient(app) as client:
            resumed = client.post(
                f"/api/v1/agent/chat/{request_id}/handoff/resume",
                headers={"X-API-Key": "test-household-key"},
                json={"action": "opened"},
            )
            repeated = client.post(
                f"/api/v1/agent/chat/{request_id}/handoff/resume",
                headers={"X-API-Key": "test-household-key"},
                json={"action": "opened"},
            )
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.json()["status"], "opened")
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(
            agent_route.conversations.list_pending(household_id="default"), []
        )

    def test_model_outage_keeps_knowledge_search_available_in_json_and_sse(self):
        from backend.app.retrieval import EmbeddingError
        from backend.app.services.knowledge_service import KnowledgeService

        class OfflineAgent(FixedReplyAgent):
            async def answer(self, *args, **kwargs):
                raise ModelTransportError("offline")

            async def answer_stream(self, *args, **kwargs):
                yield await self.answer(*args, **kwargs)

        service = KnowledgeService()
        service.retriever_mode = "hybrid"
        service.ingest_document(
            household_id="default",
            source_id="offline-guide",
            title="Care guide",
            source_type="guide",
            source_url=None,
            topic="care",
            species=None,
            trust_level="reviewed",
            verified_at=None,
            content="Dental care includes regular brushing.",
        )
        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"
        options = {
            "headers": {"X-API-Key": "test-household-key"},
            "json": {"message": "查知识库：dental brushing"},
        }
        with (
            patch.object(agent_route, "agent", OfflineAgent()),
            patch.object(agent_route, "knowledge", service),
            patch.object(
                service, "_hybrid_search", side_effect=EmbeddingError("offline")
            ) as dense,
            TestClient(app) as client,
        ):
            response = client.post("/api/v1/agent/chat", **options)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["selected_tools"], ["search_knowledge"])
            self.assertIn("regular brushing", response.json()["reply"])
            streamed = client.post("/api/v1/agent/chat/stream", **options)
            self.assertIn("regular brushing", streamed.text)
            sources = response.json()["sources"]
            self.assertTrue(sources)
            self.assertIn(
                f"event: sources\ndata: {json.dumps({'sources': sources}, ensure_ascii=False)}",
                streamed.text,
            )
            self.assertIn(
                'event: done\ndata: {"selected_tools": ["search_knowledge"], "stop_reason": "local_fallback"}',
                streamed.text,
            )
            dense.assert_not_called()
            hits = service.search(household_id="default", query="dental brushing")
            self.assertEqual(hits[0].source_id, "offline-guide")
            dense.assert_called_once()

    def test_rate_limit_from_the_nested_graph_has_public_error_in_both_formats(self):
        import httpx

        class ReadToolDiscovery(ContentOnlyMCPClient):
            async def list_tools(self, *, api_key):
                catalog = await super().list_tools(api_key=api_key)
                catalog["tools"].append(
                    {
                        "name": "search_knowledge",
                        "description": "Search reference passages.",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                )
                return catalog

        class RateLimitedModel(EmptyStreamFallbackAgent):
            def __init__(self):
                super().__init__()
                self.mcp_client = ReadToolDiscovery()

            async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
                upstream = httpx.Response(
                    429, request=httpx.Request("POST", "https://model.example/v1")
                )
                try:
                    upstream.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    raise ModelTransportError("synthetic provider rate limit") from exc

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"
        with (
            patch.object(agent_route, "agent", RateLimitedModel()),
            TestClient(app) as client,
        ):
            for message in (
                "查看 DouDou 最近的护理记录",
                "从知识库引用 Mochi 体检时记录的体重。",
                "你好",
                "分析一下 Mochi 的情况",
            ):
                with self.subTest(message=message):
                    options = {
                        "headers": {"X-API-Key": "test-household-key"},
                        "json": {
                            "message": message,
                            "client_timezone": "Asia/Shanghai",
                        },
                    }
                    ordinary = client.post("/api/v1/agent/chat", **options)
                    streamed = client.post("/api/v1/agent/chat/stream", **options)
                    self.assertEqual(ordinary.status_code, 502)
                    self.assertIn("event: error", streamed.text)
                    self.assertIn('"code": "model_transport_error"', streamed.text)
                    self.assertNotIn("synthetic provider rate limit", streamed.text)

    def test_model_timeout_reads_todays_feeding_in_browser_timezone(self) -> None:
        class UnreachableModel(EmptyStreamFallbackAgent):
            async def _chat_completion(self, messages, *, tools=None, tool_choice=None):
                raise ModelTransportError("offline provider")

        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"
        for pet in ("Mochi", "Milo"):
            PetService().create(household_id="default", name=pet, species="cat")
        care = CareEventService()
        for timestamp in ("2026-12-15T15:59:00+00:00", "2026-12-15T16:05:00+00:00"):
            care.create(
                CareEventCreate(
                    pet_name="Mochi",
                    event_type="feeding",
                    occurred_at=timestamp,
                    description="喂了一袋湿粮",
                ),
                household_id="default",
                idempotency_key=timestamp,
            )
        with (
            patch.object(agent_route, "agent", UnreachableModel()),
            patch.object(agent_route, "datetime", wraps=datetime) as clock,
            TestClient(app) as client,
        ):
            clock.now.side_effect = lambda zone: datetime.fromisoformat(
                "2026-12-15T16:10:00+00:00"
            ).astimezone(zone)
            for message, expected in (
                ("Mochi今天喂食了吗", "Mochi 有 1 条喂食记录，最近一条是 00:05"),
                ("Milo今天喂食了吗？", "尚未查到 Milo 的喂食记录"),
                ("帮Mochi记录喂了一袋湿粮", "event: error"),
            ):
                with self.subTest(message=message):
                    response = client.post(
                        "/api/v1/agent/chat/stream",
                        headers={"X-API-Key": "test-household-key"},
                        json={
                            "message": message,
                            "ui_workflows": True,
                            "client_timezone": "Asia/Shanghai",
                        },
                    )
                    self.assertIn(expected, response.text)
                    if expected != "event: error":
                        self.assertIn("2026-12-16（Asia/Shanghai）", response.text)
                        self.assertIn(
                            'event: done\ndata: {"selected_tools": ["list_care_events"], "stop_reason": "local_fallback"}',
                            response.text,
                        )

    def test_stream_endpoint_emits_care_history_fallback_and_done(self) -> None:
        app = FastAPI()
        app.include_router(agent_route.router, prefix="/api/v1/agent")
        app.dependency_overrides[get_household_id] = lambda: "default"

        with patch.object(agent_route, "agent", EmptyStreamFallbackAgent()):
            with self.assertLogs("backend", level="INFO") as captured_logs:
                with TestClient(app) as client:
                    response = client.post(
                        "/api/v1/agent/chat/stream",
                        headers={"X-API-Key": "test-household-key"},
                        json={"message": "DouDou 最近有哪些护理记录？"},
                    )

        self.assertEqual(response.status_code, 200)
        request_id = response.headers["x-request-id"]
        log_events = [
            json.loads(record.getMessage())
            for record in captured_logs.records
            if record.getMessage().startswith("{")
        ]
        request_event = next(
            event for event in log_events if event.get("event") == "agent_request"
        )
        self.assertEqual(request_event["request_id"], request_id)
        self.assertEqual(request_event["route"], "chat_stream")
        self.assertEqual(request_event["status"], "ok")
        self.assertEqual(request_event["selected_tools"], ["list_care_events"])
        self.assertGreaterEqual(request_event["duration_ms"], 0)
        serialized_logs = "\n".join(
            record.getMessage() for record in captured_logs.records
        )
        self.assertNotIn("test-household-key", serialized_logs)
        self.assertNotIn("DouDou 最近有哪些护理记录？", serialized_logs)
        self.assertTrue(
            response.headers["content-type"].startswith("text/event-stream")
        )
        frames = [frame for frame in response.text.strip().split("\n\n") if frame]
        parsed = []
        for frame in frames:
            cursor, event_name, data_line = frame.splitlines()
            self.assertEqual(cursor, f"id: {len(parsed) + 1}")
            parsed.append(
                {
                    "event": event_name.removeprefix("event: "),
                    "data": json.loads(data_line.removeprefix("data: ")),
                }
            )

        token_text = "".join(
            item["data"]["text"] for item in parsed if item["event"] == "token"
        )
        self.assertIn("DouDou最近的护理记录", token_text)
        self.assertIn("2026-12-11T18:46:00+08:00", token_text)
        self.assertIn("喂食", token_text)
        self.assertIn("吃了半包罐头", token_text)
        self.assertEqual(
            parsed[-1],
            {
                "event": "done",
                "data": {
                    "selected_tools": ["list_care_events"],
                    "stop_reason": "model_final",
                    "specialist_receipts": [
                        {
                            "specialist": "household",
                            "status": "SUCCESS",
                            "stop_reason": "model_final",
                            "evidence": [],
                        }
                    ],
                },
            },
        )
        self.assertNotIn("error", [item["event"] for item in parsed])


if __name__ == "__main__":
    unittest.main()
