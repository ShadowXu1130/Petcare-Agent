"""Integration checks for MCP care-event drafts and confirmation."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.agent.context_manager import ContextManager
from backend.app.db import database
from backend.app.db.repositories.conversation_repository import ConversationRepository
from backend.app.db.repositories.household_repository import HouseholdRepository
from backend.app.services.care_event_service import CareEventService
from mcp_server import server as mcp_server
from backend.app.api.v1.routes.mcp_tools import router as mcp_tools_router
from backend.app.api.v1.routes.agent import care_action_graph, router as agent_router


def structured_result(response) -> dict | list:
    payload = response.json()["structuredContent"]
    if isinstance(payload, dict) and set(payload) == {"result"}:
        return payload["result"]
    return payload


class MCPCareEventWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        root = Path(self.temp_directory.name)
        self.database_path_patch = patch.object(
            database, "DATABASE_PATH", root / "test.db"
        )
        self.data_directory_patch = patch.object(database, "DATA_DIRECTORY", root)
        self.database_path_patch.start()
        self.data_directory_patch.start()
        self.environment_patch = patch.dict(
            os.environ,
            {
                "PETCARE_API_KEY": "test-default-household-key",
                "PETCARE_MCP_API_KEY": "test-default-household-key",
                "PETCARE_DATABASE_PATH": str(root / "test.db"),
                "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                    [
                        {
                            "id": "default",
                            "name": "Test Household",
                            "api_key": "test-default-household-key",
                        },
                        {
                            "id": "other",
                            "name": "Other Test Household",
                            "api_key": "test-other-household-key",
                        },
                    ]
                ),
            },
        )
        self.environment_patch.start()
        mcp_server._resolved_household_id = None
        database.initialize_database()
        self.household_id = HouseholdRepository().resolve_api_key(
            "test-default-household-key"
        )
        self.assertEqual(self.household_id, "default")
        mcp_server.pet_service.create(
            household_id=self.household_id,
            name="TestPet",
            species="cat",
        )
        mcp_server.pet_service.create(
            household_id="other",
            name="OtherPet",
            species="dog",
        )

    def tearDown(self) -> None:
        mcp_server._resolved_household_id = None
        self.environment_patch.stop()
        self.data_directory_patch.stop()
        self.database_path_patch.stop()
        self.temp_directory.cleanup()

    def prepare(self, *, pet_name: str = "TestPet") -> dict:
        return mcp_server.prepare_care_event(
            pet_name=pet_name,
            event_type="feeding",
            occurred_at="2026-12-10T12:00:00+08:00",
            description="Integration test feeding event",
            quantity="one test portion",
        )

    def care_events(self, household_id: str = "default") -> list[dict]:
        return CareEventService().list(
            household_id=household_id,
            pet_name=None,
            limit=20,
        )

    def test_prepare_stores_draft_without_creating_care_event(self) -> None:
        result = self.prepare()

        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertFalse(result["saved"])
        self.assertIn("TestPet", result["confirmation_summary"])
        self.assertEqual(self.care_events(), [])

        state = ConversationRepository().get(
            result["conversation_id"], household_id=self.household_id
        )
        self.assertIsNotNone(state)
        self.assertEqual(state["status"], "awaiting_confirmation")
        self.assertEqual(
            SQLAlchemyCheckpointSaver(household_id=self.household_id).thread_status(
                f"care-action:{result['conversation_id']}"
            ),
            "paused",
        )

    def test_declining_confirmation_does_not_create_care_event(self) -> None:
        draft = self.prepare()

        result = mcp_server.confirm_care_event(
            conversation_id=draft["conversation_id"],
            user_confirmed=False,
        )

        self.assertFalse(result["saved"])
        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertEqual(self.care_events(), [])

    def test_cancel_marks_draft_cancelled_without_creating_care_event(self) -> None:
        draft = self.prepare()

        result = mcp_server.cancel_care_event(draft["conversation_id"])

        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(result["saved"])
        self.assertEqual(self.care_events(), [])

    def test_cancelled_draft_cannot_be_confirmed_later(self) -> None:
        draft = self.prepare()
        mcp_server.cancel_care_event(draft["conversation_id"])

        with self.assertRaisesRegex(ValueError, "cannot be confirmed"):
            mcp_server.confirm_care_event(
                conversation_id=draft["conversation_id"],
                user_confirmed=True,
            )

        self.assertEqual(self.care_events(), [])

    def test_confirm_saves_once_even_when_retried(self) -> None:
        draft = self.prepare()

        first = mcp_server.confirm_care_event(
            conversation_id=draft["conversation_id"],
            user_confirmed=True,
        )
        second = mcp_server.confirm_care_event(
            conversation_id=draft["conversation_id"],
            user_confirmed=True,
        )

        self.assertEqual(first["status"], "completed")
        self.assertTrue(first["saved"])
        self.assertEqual(first["care_event_id"], second["care_event_id"])
        self.assertTrue(second["saved"])
        self.assertEqual(len(self.care_events()), 1)
        self.assertEqual(
            SQLAlchemyCheckpointSaver(household_id=self.household_id).thread_status(
                f"care-action:{draft['conversation_id']}"
            ),
            "completed",
        )

    def test_compaction_and_graph_reload_keep_approval_and_save_once(self):
        draft = self.prepare()
        operation_id = draft["conversation_id"]
        compressed = ContextManager(
            max_input_tokens=190, response_reserve_tokens=32
        ).rebuild(
            [
                {"role": "system", "content": "Follow the user's constraints."},
                {
                    "role": "user",
                    "content": "先预览，不要直接保存。" + "背景信息" * 150,
                },
                {"role": "user", "content": "接着处理。"},
            ]
        )
        self.assertTrue(compressed.compressed)
        self.assertIn("先预览，不要直接保存。", str(compressed.messages))
        self.assertEqual(self.care_events(), [])
        saver = SQLAlchemyCheckpointSaver(household_id=self.household_id)
        self.assertEqual(saver.thread_status(f"care-action:{operation_id}"), "paused")

        approved = care_action_graph(self.household_id).resume(
            conversation_id=operation_id, action="approved"
        )
        repeated = care_action_graph(self.household_id).resume(
            conversation_id=operation_id, action="approved"
        )
        self.assertEqual(approved["status"], "completed")
        self.assertEqual(approved["care_event_id"], repeated["care_event_id"])
        self.assertEqual(len(self.care_events()), 1)

    def test_unregistered_pet_cannot_be_prepared(self) -> None:
        with self.assertRaisesRegex(ValueError, "is not registered"):
            self.prepare(pet_name="UnknownPet")

        self.assertEqual(self.care_events(), [])

    def test_draft_cannot_be_confirmed_from_another_household(self) -> None:
        draft = self.prepare()
        mcp_server._resolved_household_id = "other"

        with self.assertRaisesRegex(ValueError, "not found in the current household"):
            mcp_server.confirm_care_event(
                conversation_id=draft["conversation_id"],
                user_confirmed=True,
            )

        self.assertEqual(self.care_events(household_id="other"), [])

    def test_authenticated_api_discovers_and_calls_mcp_tools_per_household(
        self,
    ) -> None:
        app = FastAPI()
        app.include_router(mcp_tools_router, prefix="/api/v1/mcp")

        with TestClient(app) as client:
            unauthorized = client.get("/api/v1/mcp/tools")
            blocked_tool = client.post(
                "/api/v1/mcp/tools/call",
                headers={"X-API-Key": "test-default-household-key"},
                json={"name": "drop_database", "arguments": {}},
            )
            discovered = client.get(
                "/api/v1/mcp/tools",
                headers={"X-API-Key": "test-default-household-key"},
            )
            default_result = client.post(
                "/api/v1/mcp/tools/call",
                headers={"X-API-Key": "test-default-household-key"},
                json={"name": "list_pets", "arguments": {}},
            )
            other_result = client.post(
                "/api/v1/mcp/tools/call",
                headers={"X-API-Key": "test-other-household-key"},
                json={"name": "list_pets", "arguments": {}},
            )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(blocked_tool.status_code, 400)
        self.assertEqual(discovered.status_code, 200)
        names = {tool["name"] for tool in discovered.json()["tools"]}
        self.assertTrue(
            {
                "list_pets",
                "list_care_events",
                "prepare_care_event",
            }.issubset(names)
        )
        self.assertTrue(names.isdisjoint({"confirm_care_event", "cancel_care_event"}))
        self.assertEqual(default_result.status_code, 200)
        self.assertEqual(other_result.status_code, 200)
        self.assertIn("TestPet", json.dumps(default_result.json(), ensure_ascii=False))
        self.assertNotIn(
            "OtherPet", json.dumps(default_result.json(), ensure_ascii=False)
        )
        self.assertIn("OtherPet", json.dumps(other_result.json(), ensure_ascii=False))
        self.assertNotIn("TestPet", json.dumps(other_result.json(), ensure_ascii=False))

    def test_api_mcp_bridge_completes_confirmed_write_end_to_end(self) -> None:
        app = FastAPI()
        app.include_router(mcp_tools_router, prefix="/api/v1/mcp")
        app.include_router(agent_router, prefix="/api/v1/agent")
        headers = {"X-API-Key": "test-default-household-key"}

        with TestClient(app) as client:
            prepared_response = client.post(
                "/api/v1/mcp/tools/call",
                headers=headers,
                json={
                    "name": "prepare_care_event",
                    "arguments": {
                        "pet_name": "TestPet",
                        "event_type": "feeding",
                        "occurred_at": "2026-12-10T12:00:00+08:00",
                        "description": "API MCP bridge integration test",
                        "quantity": "one test portion",
                    },
                },
            )
            self.assertEqual(prepared_response.status_code, 200)
            prepared_result = structured_result(prepared_response)
            conversation_id = prepared_result["conversation_id"]

            confirmation_payload = {
                "name": "confirm_care_event",
                "arguments": {
                    "conversation_id": conversation_id,
                    "user_confirmed": True,
                },
            }
            blocked_response = client.post(
                "/api/v1/mcp/tools/call",
                headers=headers,
                json=confirmation_payload,
            )
            self.assertEqual(blocked_response.status_code, 403)
            path = f"/api/v1/agent/actions/{conversation_id}/approve"
            confirmed_response = client.post(
                path, headers=headers, json={"confirmed": True}
            )
            retry_response = client.post(
                path,
                headers=headers,
                json={"confirmed": True},
            )
            events_response = client.post(
                "/api/v1/mcp/tools/call",
                headers=headers,
                json={
                    "name": "list_care_events",
                    "arguments": {"pet_name": "TestPet", "limit": 10},
                },
            )

        self.assertEqual(confirmed_response.status_code, 200)
        self.assertEqual(retry_response.status_code, 200)
        self.assertEqual(events_response.status_code, 200)
        confirmed_result = confirmed_response.json()
        retry_result = retry_response.json()
        self.assertEqual(confirmed_result["status"], "completed")
        self.assertEqual(retry_result["status"], "completed")
        self.assertEqual(
            confirmed_result["care_event_id"], retry_result["care_event_id"]
        )
        event_result = structured_result(events_response)
        self.assertEqual(len(event_result), 1)
        self.assertEqual(
            event_result[0]["description"], "API MCP bridge integration test"
        )

    def test_read_only_server_rejects_confirmation_before_resolving_a_draft(
        self,
    ) -> None:
        with patch.dict(os.environ, {"PETCARE_MCP_READ_ONLY": "1"}):
            with self.assertRaisesRegex(PermissionError, "only read"):
                mcp_server.confirm_care_event("unused-draft-id", user_confirmed=True)


if __name__ == "__main__":
    unittest.main()
