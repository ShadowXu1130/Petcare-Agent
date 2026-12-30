import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch

import httpx2
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer

from backend.app.db import database
from backend.app.observability.tracing import linked_trace
from backend.app.observability.traffic import skill_scope
from backend.app.services.mcp_client import MCPToolClient
from backend.app.services.pet_service import PetService
from mcp_server.http_app import HouseholdAuthentication, create_app
from mcp_server.server import list_care_events, list_pets


class MCPHTTPTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "mcp.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PETCARE_DATABASE_BACKEND": "sqlite",
                    "PETCARE_MCP_HTTP_URL": "http://127.0.0.1:8000/mcp",
                    "PETCARE_MCP_SERVERS_JSON": json.dumps(
                        {
                            "profiles": {
                                "url": "http://127.0.0.1:8001/mcp",
                                "tools": {"list_pets": "lookup"},
                            },
                            "history": {
                                "url": "http://127.0.0.1:8002/mcp",
                                "tools": {"list_care_events": "lookup"},
                            },
                        }
                    ),
                    "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                        [
                            {
                                "id": "default",
                                "name": "First",
                                "api_key": "first-fixture-key",
                            },
                            {
                                "id": "other",
                                "name": "Second",
                                "api_key": "second-fixture-key",
                            },
                        ]
                    ),
                },
            )
        )
        database.initialize_database()
        pets = PetService()
        pets.create(household_id="default", name="FirstPet", species="cat")
        pets.create(household_id="other", name="SecondPet", species="dog")

    async def test_sdk_routes_over_http_and_isolates_households(self):
        apps = {8000: create_app()}
        for port, function in ((8001, list_pets), (8002, list_care_events)):
            server = MCPServer(f"fixture-{port}")
            server.add_tool(function, name="lookup")
            app = server.streamable_http_app(stateless_http=True, json_response=True)
            app.add_middleware(HouseholdAuthentication)
            apps[port] = app

        class RoutedTransport(httpx2.AsyncBaseTransport):
            async def handle_async_request(self, request):
                transport = httpx2.ASGITransport(app=apps[request.url.port])
                return await transport.handle_async_request(request)

        client_factory = httpx2.AsyncClient
        attempts = 0

        async def routed_request(_transport, request):
            nonlocal attempts
            if request.method == "POST" and request.url.port == 8001:
                body = json.loads(request.content)
                if body.get("method") == "tools/call":
                    attempts += 1
                    if attempts == 1:
                        return httpx2.Response(429, headers={"Retry-After": "0"})
            return await RoutedTransport().handle_async_request(request)

        async with AsyncExitStack() as stack:
            for app in apps.values():
                await stack.enter_async_context(app.router.lifespan_context(app))
            async with client_factory(transport=RoutedTransport()) as http:
                denied = await http.post("http://127.0.0.1:8000/mcp", json={})
                self.assertEqual(denied.status_code, 401)
                invalid_origin = await http.post(
                    "http://127.0.0.1:8000/mcp",
                    json={},
                    headers={
                        "X-API-Key": "first-fixture-key",
                        "Origin": "https://untrusted.test",
                    },
                )
                self.assertEqual(invalid_origin.status_code, 403)

            with patch(
                "httpx2.AsyncHTTPTransport.handle_async_request",
                autospec=True,
                side_effect=routed_request,
            ):
                client = MCPToolClient()

                async def fetch(key):
                    async with client.request_session(api_key=key) as session:
                        definitions = (await session.list_tools(api_key=key))["tools"]
                        self.assertEqual(len(definitions), 6)
                        self.assertNotIn(
                            "lookup", {tool["name"] for tool in definitions}
                        )
                        schema = next(
                            tool["outputSchema"]
                            for tool in definitions
                            if tool["name"] == "list_pets"
                        )
                        self.assertIn("PetRead", schema.get("$defs", {}))
                        pets = await session.call_tool(
                            api_key=key, name="list_pets", arguments={}
                        )
                        history = await session.call_tool(
                            api_key=key, name="list_care_events", arguments={}
                        )
                        self.assertEqual(history["structuredContent"]["result"], [])
                        with self.assertRaises(ValueError):
                            await session.call_tool(
                                api_key=key, name="confirm_care_event", arguments={}
                            )
                        return [
                            pet["name"] for pet in pets["structuredContent"]["result"]
                        ]

                self.assertEqual(
                    await asyncio.gather(
                        fetch("first-fixture-key"), fetch("second-fixture-key")
                    ),
                    [["FirstPet"], ["SecondPet"]],
                )
                # A second session must preserve isolation when metadata is cached.
                self.assertEqual(await fetch("first-fixture-key"), ["FirstPet"])
                self.assertEqual(attempts, 4)

    async def test_bearer_member_sees_only_granted_tools_and_household(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "public.pem"
            path.write_bytes(
                key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
            with patch.dict(
                os.environ,
                {
                    "PETCARE_MCP_JWT_ISSUER": "https://issuer.test",
                    "PETCARE_MCP_JWT_AUDIENCE": "petcare",
                    "PETCARE_MCP_JWT_PUBLIC_KEY_FILE": str(path),
                    "PETCARE_MCP_REQUIRE_MEMBER_TOKEN": "1",
                    "PETCARE_MCP_MEMBERS_JSON": json.dumps(
                        {"reader": {"household_id": "other", "role": "care_reader"}}
                    ),
                },
            ):
                app = create_app()
        now = datetime.now(timezone.utc)
        claims = {
            "iss": "https://issuer.test",
            "aud": "petcare",
            "sub": "reader",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "household_id": "default",
            "role": "household_reader",
        }
        valid = jwt.encode(claims, key, algorithm="RS256")
        expired = jwt.encode(
            {**claims, "exp": now - timedelta(seconds=1)}, key, algorithm="RS256"
        )
        unknown = jwt.encode({**claims, "sub": "unknown"}, key, algorithm="RS256")
        url = "http://127.0.0.1:8000/mcp"
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport) as http:
                for token in (expired, unknown):
                    denied = await http.post(
                        url, json={}, headers={"Authorization": f"Bearer {token}"}
                    )
                    self.assertEqual(denied.status_code, 401)
                denied = await http.post(
                    url, json={}, headers={"X-API-Key": "first-fixture-key"}
                )
                self.assertEqual(denied.status_code, 401)
            async with httpx2.AsyncClient(
                transport=transport, headers={"Authorization": f"Bearer {valid}"}
            ) as http:
                async with streamable_http_client(url, http_client=http) as (
                    read,
                    write,
                ):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        catalog = await session.list_tools()
                        self.assertEqual(
                            {tool.name for tool in catalog.tools},
                            {"list_pets", "list_care_events", "summarize_care_events"},
                        )
                        pets = await session.call_tool("list_pets", {})
                        self.assertEqual(
                            [pet["name"] for pet in pets.structured_content["result"]],
                            ["SecondPet"],
                        )
                        forbidden = await session.call_tool(
                            "search_knowledge", {"query": "fixture"}
                        )
                        self.assertTrue(forbidden.is_error)

    async def test_raw_legacy_handshake_errors_and_http_admission(self):
        with patch.dict(
            os.environ,
            {"PETCARE_MCP_BURST": "4", "PETCARE_MCP_REQUESTS_PER_MINUTE": "1"},
        ):
            app = create_app()
        url = "http://127.0.0.1:8000/mcp"
        headers = {
            "X-API-Key": "first-fixture-key",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), headers=headers
            ) as http:
                response = await http.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "raw-fixture", "version": "1.0"},
                        },
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["id"], 1)
                self.assertEqual(
                    response.json()["result"]["protocolVersion"], "2025-11-25"
                )
                initialized = await http.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "method": "notifications/initialized",
                    },
                )
                self.assertEqual(initialized.status_code, 202)
                failed = await http.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "list_care_events",
                            "arguments": {"limit": 0},
                        },
                    },
                )
                self.assertEqual(failed.json()["id"], 2)
                self.assertTrue(failed.json()["result"]["isError"])
                invalid = await http.post(
                    url, content=b"{", headers={"Content-Type": "application/json"}
                )
                self.assertEqual(invalid.status_code, 400)
                limited = await http.post(
                    url, json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
                )
                self.assertEqual(limited.status_code, 429)
                self.assertIn("retry-after", limited.headers)

    async def test_skill_run_metadata_reaches_server_database_measurement(self):
        app = create_app()

        async def local_request(_transport, request):
            return await httpx2.ASGITransport(app=app).handle_async_request(request)

        authority = "http://127.0.0.1:8000/mcp"
        with patch.dict(
            os.environ,
            {
                "PETCARE_MCP_HTTP_URL": authority,
                "PETCARE_MCP_SERVERS_JSON": "{}",
            },
        ):
            client = MCPToolClient()
        async with app.router.lifespan_context(app):
            with (
                patch(
                    "httpx2.AsyncHTTPTransport.handle_async_request",
                    autospec=True,
                    side_effect=local_request,
                ),
                linked_trace("a" * 32),
                skill_scope(("pet_health_report", "b" * 32)),
                self.assertLogs("mcp_server.server", level="INFO") as logs,
            ):
                async with client.request_session(
                    api_key="first-fixture-key"
                ) as session:
                    await session.call_tool(
                        api_key="first-fixture-key", name="list_pets", arguments={}
                    )
        event = next(
            json.loads(record.getMessage())
            for record in logs.records
            if "mcp_downstream_summary" in record.getMessage()
        )
        self.assertEqual(event["skill_run_id"], "b" * 32)
        self.assertEqual(event["trace_id"], "a" * 32)
        self.assertGreaterEqual(event["counts"]["database.transaction"], 1)
