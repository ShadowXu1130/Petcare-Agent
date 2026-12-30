"""End-to-end checks for seeded demo records exposed through MCP tools."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import database
from backend.app.api.v1.routes.mcp_tools import router as mcp_tools_router
from backend.app.services.mcp_agent import MCPToolCallingAgent
from scripts import seed_demo_data


def structured_result(response) -> dict | list:
    payload = response.json()["structuredContent"]
    if isinstance(payload, dict) and set(payload) == {"result"}:
        return payload["result"]
    return payload


class DemoMCPWorkflowTests(unittest.TestCase):
    def test_seeded_care_history_and_knowledge_citations_are_available_via_mcp(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            data_directory = root / "data"
            database_path = data_directory / "petcare.db"
            api_key = "demo-integration-key-1234567890"
            household_config = json.dumps(
                [
                    {
                        "id": "default",
                        "name": "Demo Integration Household",
                        "api_key": api_key,
                    }
                ]
            )
            with (
                patch.object(seed_demo_data, "DEMO_DATA_DIRECTORY", data_directory),
                patch.object(seed_demo_data, "DEMO_DATABASE_PATH", database_path),
                patch.object(database, "DATA_DIRECTORY", data_directory),
                patch.object(database, "DATABASE_PATH", database_path),
                patch.dict(
                    os.environ,
                    {
                        "PETCARE_HOUSEHOLDS_JSON": household_config,
                        "PETCARE_MCP_API_KEY": api_key,
                        "KNOWLEDGE_RETRIEVER": "bm25",
                    },
                ),
                patch.object(sys, "argv", ["seed_demo_data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                seed_demo_data.main()

                app = FastAPI()
                app.include_router(mcp_tools_router, prefix="/api/v1/mcp")
                headers = {"X-API-Key": api_key}
                with TestClient(app) as client:
                    care_response = client.post(
                        "/api/v1/mcp/tools/call",
                        headers=headers,
                        json={
                            "name": "list_care_events",
                            "arguments": {"pet_name": "Mochi", "limit": 10},
                        },
                    )
                    knowledge_response = client.post(
                        "/api/v1/mcp/tools/call",
                        headers=headers,
                        json={
                            "name": "search_knowledge",
                            "arguments": {
                                "query": "Mochi routine wellness visit owner recorded weight 4.2 kg",
                                "limit": 5,
                                "species": "cat",
                                "topic": "visit",
                            },
                        },
                    )

        self.assertEqual(care_response.status_code, 200)
        care_events = structured_result(care_response)
        self.assertIsInstance(care_events, list)
        self.assertEqual(len(care_events), 2)
        self.assertEqual(
            {event["event_type"] for event in care_events},
            {"feeding", "appointment"},
        )
        self.assertTrue(
            any(
                event["description"] == "Demo record: routine wellness visit."
                for event in care_events
            )
        )
        self.assertTrue(all(event["pet_name"] == "Mochi" for event in care_events))
        feeding_event = next(
            event for event in care_events if event["event_type"] == "feeding"
        )
        self.assertEqual(feeding_event["quantity"], "half a pouch")
        self.assertTrue(feeding_event["occurred_at"].endswith("+08:00"))

        self.assertEqual(knowledge_response.status_code, 200)
        knowledge_result = structured_result(knowledge_response)
        self.assertIsInstance(knowledge_result, dict)
        results = knowledge_result["results"]
        self.assertTrue(results)
        hit = next(
            result
            for result in results
            if result["source_id"] == "demo-mochi-visit-note"
        )
        self.assertEqual(
            hit["citation"],
            "Mochi sample clinic note (fictional) > Sample clinic note > Visit",
        )
        self.assertEqual(hit["source_type"], "owner_document")
        self.assertEqual(hit["trust_level"], "owner_document")
        self.assertEqual(hit["species"], "cat")
        self.assertEqual(hit["topic"], "visit")
        self.assertIn("Fictional demo record only", hit["text"])
        self.assertIn("4.2 kg", hit["text"])

        frontend_sources = MCPToolCallingAgent._knowledge_citations(
            [("search_knowledge", knowledge_result)]
        )
        self.assertEqual(
            frontend_sources,
            [
                {
                    "citation": hit["citation"],
                    "source_url": None,
                    "trust_level": "owner_document",
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
