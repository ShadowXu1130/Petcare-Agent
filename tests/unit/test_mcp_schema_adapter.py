import unittest
from unittest.mock import patch

import httpx

from backend.app.agent.tool_observation import argument_errors
from backend.app.agent.tool_schema import ToolSchemaError, function_tool
from backend.app.services.anthropic_adapter import AnthropicModelAdapter
from backend.app.services.model_adapter import ModelOutputTruncated


class ToolSchemaTests(unittest.TestCase):
    def test_model_schema_expands_references_without_mutating_validation_schema(self):
        original = {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "quantity": {"$ref": "#/$defs/Quantity"},
            },
            "$defs": {
                "Quantity": {
                    "title": "Quantity",
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                }
            },
            "required": ["quantity"],
        }
        mapped = function_tool(
            {"name": "list", "inputSchema": original}, dialect="gemini"
        )
        schema = mapped["function"]["parameters"]
        self.assertEqual(schema["properties"]["quantity"]["maximum"], 20)
        self.assertIn("title", schema["properties"])
        self.assertNotIn("title", schema["properties"]["quantity"])
        self.assertEqual(
            original["properties"]["quantity"], {"$ref": "#/$defs/Quantity"}
        )
        self.assertEqual(
            argument_errors({"quantity": 21}, original)[0]["rule"], "maximum"
        )

    def test_external_and_recursive_references_cannot_enter_menu(self):
        for reference in ("https://fixture.test/schema.json", "#/properties/loop"):
            with self.subTest(reference=reference), self.assertRaises(ToolSchemaError):
                function_tool(
                    {
                        "name": "loop",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"loop": {"$ref": reference}},
                        },
                    },
                    dialect="openai",
                )


class AnthropicContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_tool_request_and_result_round_trip(self):
        adapter = AnthropicModelAdapter(
            base_url="https://fixture.test/v1",
            model="fixture",
            api_key="fixture",
            timeout_seconds=1,
            max_output_tokens=512,
        )
        requests = []

        def respond(request):
            import json

            self.assertEqual(request.url.path, "/v1/messages")
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json=(
                    {
                        "stop_reason": "tool_use",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "call-1",
                                "name": "list_pets",
                                "input": {},
                            }
                        ],
                    }
                    if len(requests) == 1
                    else {
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "已查询"}],
                    }
                ),
            )

        make_http = httpx.AsyncClient
        with patch(
            "backend.app.services.anthropic_adapter.httpx.AsyncClient",
            side_effect=lambda **kwargs: make_http(
                transport=httpx.MockTransport(respond), **kwargs
            ),
        ):
            messages = [
                {"role": "system", "content": "instructions"},
                {"role": "user", "content": "查询"},
            ]
            tools = [
                function_tool(
                    {"name": "list_pets", "inputSchema": {"type": "object"}},
                    dialect="openai",
                )
            ]
            first = await adapter.complete(
                messages, tools=tools, tool_choice="required"
            )
            messages.extend(
                [
                    first["choices"][0]["message"],
                    {
                        "role": "tool",
                        "tool_call_id": "call-1",
                        "content": '{"status": "ok", "data": []}',
                    },
                ]
            )
            final = await adapter.complete(messages, tools=tools)
        self.assertEqual(requests[0]["tool_choice"], {"type": "any"})
        self.assertEqual(requests[0]["tools"][0]["input_schema"], {"type": "object"})
        self.assertEqual(
            requests[1]["messages"][-1]["content"][0]["tool_use_id"], "call-1"
        )
        self.assertEqual(final["choices"][0]["message"]["content"], "已查询")
        with self.assertRaises(ModelOutputTruncated):
            adapter._completion({"stop_reason": "max_tokens", "content": []})
